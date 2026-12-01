#include "pch.h"
#include "Undocumented.h"
#include "Tools.h"
#include "EnumNames.h"
#include "MFTools.h"
#include "FrameGenerator.h"
#include "MediaStream.h"
#include "MediaSource.h"

// Phase 1 probe layout (Global\EyeX1MF_Probe). Phase 2 replaces it with the real frame buffer.
struct EyeX1Probe
{
	DWORD magic;          // 'EYX1'
	DWORD version;        // 1
	DWORD sourcePid;
	DWORD width, height, fps;
	volatile LONG frames; // incremented by the source per frame served
	volatile LONG appWrites; // incremented by the app, read back by nobody yet (proves write access)
};
static const wchar_t* PROBE_NAME = L"Global\\EyeX1MF_Probe";
// SYSTEM, LOCAL SERVICE and interactive users get full access; Frame Server runs as LOCAL SERVICE
static const wchar_t* PROBE_SDDL = L"D:(A;;GA;;;SY)(A;;GA;;;LS)(A;;GA;;;IU)";

static HRESULT AddVideoType(std::vector<wil::com_ptr_nothrow<IMFMediaType>>& types, REFGUID subtype, UINT width, UINT height, UINT fps)
{
	wil::com_ptr_nothrow<IMFMediaType> type;
	RETURN_IF_FAILED(MFCreateMediaType(&type));
	type->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
	type->SetGUID(MF_MT_SUBTYPE, subtype);
	MFSetAttributeSize(type.get(), MF_MT_FRAME_SIZE, width, height);
	const bool nv12 = subtype == MFVideoFormat_NV12;
	type->SetUINT32(MF_MT_DEFAULT_STRIDE, nv12 ? width : width * 4);
	type->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
	type->SetUINT32(MF_MT_ALL_SAMPLES_INDEPENDENT, TRUE);
	MFSetAttributeRatio(type.get(), MF_MT_FRAME_RATE, fps, 1);
	type->SetUINT32(MF_MT_AVG_BITRATE, (UINT32)((UINT64)width * height * (nv12 ? 12 : 32) * fps));
	MFSetAttributeRatio(type.get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
	types.push_back(type);
	return S_OK;
}

HRESULT MediaStream::Initialize(IMFMediaSource* source, int index)
{
	RETURN_HR_IF_NULL(E_POINTER, source);
	_source = source;
	_index = index;
	LARGE_INTEGER f;
	QueryPerformanceFrequency(&f);
	_qpcFreq = f.QuadPart;

	RETURN_IF_FAILED(SetGUID(MF_DEVICESTREAM_STREAM_CATEGORY, PINNAME_VIDEO_CAPTURE));
	RETURN_IF_FAILED(SetUINT32(MF_DEVICESTREAM_STREAM_ID, index));
	RETURN_IF_FAILED(SetUINT32(MF_DEVICESTREAM_FRAMESERVER_SHARED, 1));
	RETURN_IF_FAILED(SetUINT32(MF_DEVICESTREAM_ATTRIBUTE_FRAMESOURCE_TYPES, MFFrameSourceTypes::MFFrameSourceTypes_Color));

	RETURN_IF_FAILED(MFCreateEventQueue(&_queue));

	// NV12 first (the PC pipeline is NV12 end to end), RGB32 for clients that want it.
	// 1080p and 720p, each at 30 and 60 fps. The first entry is the default.
	std::vector<wil::com_ptr_nothrow<IMFMediaType>> list;
	for (auto& subtype : { MFVideoFormat_NV12, MFVideoFormat_RGB32 })
	{
		RETURN_IF_FAILED(AddVideoType(list, subtype, 1920, 1080, 30));
		RETURN_IF_FAILED(AddVideoType(list, subtype, 1920, 1080, 60));
		RETURN_IF_FAILED(AddVideoType(list, subtype, 1280, 720, 30));
		RETURN_IF_FAILED(AddVideoType(list, subtype, 1280, 720, 60));
	}
	auto types = wil::make_unique_cotaskmem_array<wil::com_ptr_nothrow<IMFMediaType>>(list.size());
	for (size_t i = 0; i < list.size(); i++)
	{
		types[i] = wil::com_ptr_nothrow<IMFMediaType>(list[i]).detach(); // the array owns one reference
	}

	RETURN_IF_FAILED_MSG(MFCreateStreamDescriptor(_index, (DWORD)types.size(), types.get(), &_descriptor), "MFCreateStreamDescriptor failed");

	wil::com_ptr_nothrow<IMFMediaTypeHandler> handler;
	RETURN_IF_FAILED(_descriptor->GetMediaTypeHandler(&handler));
	TraceMFAttributes(handler.get(), L"MediaTypeHandler");
	RETURN_IF_FAILED(handler->SetCurrentMediaType(types[0]));
	_type = list[0];

	return S_OK;
}

// (Re)creates the frame generator when there is none yet or the frame size changed.
HRESULT MediaStream::EnsureGenerator()
{
	if (_generator && _generator->Width() == _width && _generator->Height() == _height)
		return S_OK;

	_generator = std::make_unique<FrameGenerator>();
	if (_d3dManager)
	{
		RETURN_IF_FAILED(_generator->SetD3DManager(_d3dManager.get(), _width, _height));
	}
	return S_OK;
}

// Waits until the next frame is due, so clients get the negotiated rate (VCamSample served 200-500 fps).
void MediaStream::PaceFrame()
{
	const LONGLONG period = _qpcFreq / _fps;
	LARGE_INTEGER now;
	QueryPerformanceCounter(&now);
	if (!_nextDue || now.QuadPart > _nextDue + period)
	{
		// first frame, or we fell more than a frame behind: restart the clock instead of bursting
		_nextDue = now.QuadPart;
	}
	else if (now.QuadPart < _nextDue)
	{
		auto ms = (DWORD)((_nextDue - now.QuadPart) * 1000 / _qpcFreq);
		if (ms)
		{
			Sleep(ms);
		}
		do
		{
			QueryPerformanceCounter(&now);
		} while (now.QuadPart < _nextDue);
	}
	_nextDue += period;
}

void MediaStream::OpenProbe()
{
	if (_probe)
		return;

	wil::unique_hlocal_security_descriptor sd;
	if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(PROBE_SDDL, SDDL_REVISION_1, wil::out_param_ptr<PSECURITY_DESCRIPTOR*>(sd), nullptr))
	{
		WINTRACE(L"MediaStream probe: SDDL failed %u", GetLastError());
		return;
	}
	SECURITY_ATTRIBUTES sa{ sizeof(sa), sd.get(), FALSE };
	_probeMap = CreateFileMappingW(INVALID_HANDLE_VALUE, &sa, PAGE_READWRITE, 0, sizeof(EyeX1Probe), PROBE_NAME);
	if (!_probeMap)
	{
		// expected outside Frame Server (an unelevated test harness has no SeCreateGlobalPrivilege)
		WINTRACE(L"MediaStream probe: CreateFileMapping failed %u", GetLastError());
		return;
	}
	_probe = (EyeX1Probe*)MapViewOfFile(_probeMap, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(EyeX1Probe));
	if (!_probe)
	{
		CloseHandle(_probeMap);
		_probeMap = nullptr;
		return;
	}
	_probe->magic = 'EYX1';
	_probe->version = 1;
	_probe->sourcePid = GetCurrentProcessId();
}

void MediaStream::CloseProbe()
{
	if (_probe)
	{
		UnmapViewOfFile(_probe);
		_probe = nullptr;
	}
	if (_probeMap)
	{
		CloseHandle(_probeMap);
		_probeMap = nullptr;
	}
}

HRESULT MediaStream::Start(IMFMediaType* type)
{
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue || !_allocator);

	if (type)
	{
		_type = type;
	}
	RETURN_HR_IF(E_UNEXPECTED, !_type);
	RETURN_IF_FAILED(_type->GetGUID(MF_MT_SUBTYPE, &_format));
	RETURN_IF_FAILED(MFGetAttributeSize(_type.get(), MF_MT_FRAME_SIZE, &_width, &_height));
	UINT32 num = 30, den = 1;
	MFGetAttributeRatio(_type.get(), MF_MT_FRAME_RATE, &num, &den);
	_fps = den ? max(1u, num / den) : 30;
	WINTRACE(L"MediaStream::Start format: %s %ux%u@%u", GUID_ToStringW(_format).c_str(), _width, _height, _fps);

	// at this point, set D3D manager may have not been called
	// so we want to create a D2D1 renter target anyway
	RETURN_IF_FAILED(EnsureGenerator());
	RETURN_IF_FAILED(_generator->EnsureRenderTarget(_width, _height));

	if (_state != MF_STREAM_STATE_STOPPED)
	{
		// restart (possibly with a new type): the allocator was initialised for the old one
		RETURN_IF_FAILED(_allocator->UninitializeSampleAllocator());
	}
	RETURN_IF_FAILED(_allocator->InitializeSampleAllocator(10, _type.get()));
	_nextDue = 0;
	OpenProbe();
	if (_probe)
	{
		_probe->width = _width;
		_probe->height = _height;
		_probe->fps = _fps;
	}
	RETURN_IF_FAILED(_queue->QueueEventParamVar(MEStreamStarted, GUID_NULL, S_OK, nullptr));
	_state = MF_STREAM_STATE_RUNNING;
	return S_OK;
}

HRESULT MediaStream::Stop()
{
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue || !_allocator);

	RETURN_IF_FAILED(_allocator->UninitializeSampleAllocator());
	RETURN_IF_FAILED(_queue->QueueEventParamVar(MEStreamStopped, GUID_NULL, S_OK, nullptr));
	_state = MF_STREAM_STATE_STOPPED;
	return S_OK;
}

MFSampleAllocatorUsage MediaStream::GetAllocatorUsage()
{
	return MFSampleAllocatorUsage_UsesProvidedAllocator;
}

HRESULT MediaStream::SetAllocator(IUnknown* allocator)
{
	RETURN_HR_IF_NULL(E_POINTER, allocator);
	_allocator.reset();
	RETURN_HR(allocator->QueryInterface(&_allocator));
}

HRESULT MediaStream::SetD3DManager(IUnknown* manager)
{
	RETURN_HR_IF_NULL(E_POINTER, manager);

	// comment these lines to force CPU usage
	RETURN_IF_FAILED(_allocator->SetDirectXManager(manager));
	_d3dManager = manager;
	_generator.reset(); // rebuilt on the GPU path at the current size
	RETURN_IF_FAILED(EnsureGenerator());
	return S_OK;
}

void MediaStream::Shutdown()
{
	CloseProbe();
	if (_queue)
	{
		LOG_IF_FAILED_MSG(_queue->Shutdown(), "Queue shutdown failed");
		_queue.reset();
	}

	_descriptor.reset();
	_source.reset();
	_attributes.reset();
}

// IMFMediaEventGenerator
STDMETHODIMP MediaStream::BeginGetEvent(IMFAsyncCallback* pCallback, IUnknown* punkState)
{
	//WINTRACE(L"MediaSource::BeginGetEvent");
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue);

	RETURN_IF_FAILED(_queue->BeginGetEvent(pCallback, punkState));
	return S_OK;
}

STDMETHODIMP MediaStream::EndGetEvent(IMFAsyncResult* pResult, IMFMediaEvent** ppEvent)
{
	//WINTRACE(L"MediaStream::EndGetEvent");
	RETURN_HR_IF_NULL(E_POINTER, ppEvent);
	*ppEvent = nullptr;
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue);

	RETURN_IF_FAILED(_queue->EndGetEvent(pResult, ppEvent));
	return S_OK;
}

STDMETHODIMP MediaStream::GetEvent(DWORD dwFlags, IMFMediaEvent** ppEvent)
{
	WINTRACE(L"MediaStream::GetEvent");
	RETURN_HR_IF_NULL(E_POINTER, ppEvent);
	*ppEvent = nullptr;
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue);

	RETURN_IF_FAILED(_queue->GetEvent(dwFlags, ppEvent));
	return S_OK;
}

STDMETHODIMP MediaStream::QueueEvent(MediaEventType met, REFGUID guidExtendedType, HRESULT hrStatus, const PROPVARIANT* pvValue)
{
	WINTRACE(L"MediaStream::QueueEvent");
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_queue);

	RETURN_IF_FAILED(_queue->QueueEventParamVar(met, guidExtendedType, hrStatus, pvValue));
	return S_OK;
}

// IMFMediaStream
STDMETHODIMP MediaStream::GetMediaSource(IMFMediaSource** ppMediaSource)
{
	WINTRACE(L"MediaSource::GetMediaSource");
	RETURN_HR_IF_NULL(E_POINTER, ppMediaSource);
	*ppMediaSource = nullptr;
	RETURN_HR_IF(MF_E_SHUTDOWN, !_source);

	RETURN_IF_FAILED(_source.copy_to(ppMediaSource));
	return S_OK;
}

STDMETHODIMP MediaStream::GetStreamDescriptor(IMFStreamDescriptor** ppStreamDescriptor)
{
	WINTRACE(L"MediaStream::GetStreamDescriptor");
	RETURN_HR_IF_NULL(E_POINTER, ppStreamDescriptor);
	*ppStreamDescriptor = nullptr;
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_descriptor);

	RETURN_IF_FAILED(_descriptor.copy_to(ppStreamDescriptor));
	return S_OK;
}

STDMETHODIMP MediaStream::RequestSample(IUnknown* pToken)
{
	//WINTRACE(L"MediaStream::RequestSample pToken:%p", pToken);
	winrt::slim_lock_guard lock(_lock);
	RETURN_HR_IF(MF_E_SHUTDOWN, !_allocator || !_queue);

	RETURN_HR_IF(MF_E_NOT_INITIALIZED, !_generator);

	PaceFrame();
	wil::com_ptr_nothrow<IMFSample> sample;
	RETURN_IF_FAILED(_allocator->AllocateSample(&sample));
	RETURN_IF_FAILED(sample->SetSampleTime(MFGetSystemTime()));
	RETURN_IF_FAILED(sample->SetSampleDuration(10000000LL / _fps));

	// generate frame
	wil::com_ptr_nothrow<IMFSample> outSample;
	RETURN_IF_FAILED(_generator->Generate(sample.get(), _format, &outSample));
	if (_probe)
	{
		InterlockedIncrement(&_probe->frames);
	}

	if (pToken)
	{
		RETURN_IF_FAILED(outSample->SetUnknown(MFSampleExtension_Token, pToken));
	}
	RETURN_IF_FAILED(_queue->QueueEventParamUnk(MEMediaSample, GUID_NULL, S_OK, outSample.get()));
	return S_OK;
}

// IMFMediaStream2
STDMETHODIMP MediaStream::SetStreamState(MF_STREAM_STATE value)
{
	WINTRACE(L"MediaStream::SetStreamState current:%u value:%u", _state, value);
	if (_state = value)
		return S_OK;
	switch (value)
	{
	case MF_STREAM_STATE_PAUSED:
		if (_state != MF_STREAM_STATE_RUNNING)
			RETURN_HR(MF_E_INVALID_STATE_TRANSITION);

		_state = value;
		break;

	case MF_STREAM_STATE_RUNNING:
		RETURN_IF_FAILED(Start(nullptr));
		break;

	case MF_STREAM_STATE_STOPPED:
		RETURN_IF_FAILED(Stop());
		break;

	default:
		RETURN_HR(MF_E_INVALID_STATE_TRANSITION);
		break;
	}
	return S_OK;
}

STDMETHODIMP MediaStream::GetStreamState(MF_STREAM_STATE* value)
{
	WINTRACE(L"MediaStream::GetStreamState state:%u", _state);
	RETURN_HR_IF_NULL(E_POINTER, value);
	*value = _state;
	return S_OK;
}

// IKsControl
STDMETHODIMP_(NTSTATUS) MediaStream::KsProperty(PKSPROPERTY property, ULONG length, LPVOID data, ULONG dataLength, ULONG* bytesReturned)
{
	WINTRACE(L"MediaStream::KsProperty len:%u data:%p dataLength:%u", length, data, dataLength);
	RETURN_HR_IF_NULL(E_POINTER, property);
	RETURN_HR_IF_NULL(E_POINTER, bytesReturned);
	winrt::slim_lock_guard lock(_lock);

	WINTRACE(L"MediaStream::KsProperty prop:%s", PKSIDENTIFIER_ToString(property, length).c_str());

	return HRESULT_FROM_WIN32(ERROR_SET_NOT_FOUND);
}

STDMETHODIMP_(NTSTATUS) MediaStream::KsMethod(PKSMETHOD method, ULONG length, LPVOID data, ULONG dataLength, ULONG* bytesReturned)
{
	WINTRACE(L"MediaStream::KsMethod len:%u data:%p dataLength:%u", length, data, dataLength);
	RETURN_HR_IF_NULL(E_POINTER, method);
	RETURN_HR_IF_NULL(E_POINTER, bytesReturned);
	winrt::slim_lock_guard lock(_lock);

	WINTRACE(L"MediaStream::KsMethod method:%s", PKSIDENTIFIER_ToString(method, length).c_str());

	return HRESULT_FROM_WIN32(ERROR_SET_NOT_FOUND);
}

STDMETHODIMP_(NTSTATUS) MediaStream::KsEvent(PKSEVENT evt, ULONG length, LPVOID data, ULONG dataLength, ULONG* bytesReturned)
{
	WINTRACE(L"MediaStream::KsEvent evt:%p len:%u data:%p dataLength:%u", evt, length, data, dataLength);
	RETURN_HR_IF_NULL(E_POINTER, bytesReturned);
	winrt::slim_lock_guard lock(_lock);

	WINTRACE(L"MediaStream::KsEvent event:%s", PKSIDENTIFIER_ToString(evt, length).c_str());
	return HRESULT_FROM_WIN32(ERROR_SET_NOT_FOUND);
}
