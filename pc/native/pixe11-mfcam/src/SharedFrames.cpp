#include "pch.h"
#include "SharedFrames.h"

using namespace SharedFramesLayout;

// SYSTEM, LOCAL SERVICE (Frame Server) and interactive users (the Pixe11 app) get full access
static const wchar_t* MAPPING_SDDL = L"D:(A;;GA;;;SY)(A;;GA;;;LS)(A;;GA;;;IU)";
static const LONGLONG STALE_AFTER_MS = 1000;

static LONGLONG Now()
{
	LARGE_INTEGER t;
	QueryPerformanceCounter(&t);
	return t.QuadPart;
}

// The app writes these from another process: read them fresh every time, in program order
// (MSVC x64 /volatile:ms gives volatile reads acquire semantics; the fences make it explicit).
UINT32 SharedFrames::Get(UINT32 offset) const
{
	return *(volatile UINT32*)(_view + offset);
}

void SharedFrames::Set(UINT32 offset, UINT32 value)
{
	*(volatile UINT32*)(_view + offset) = value;
}

void SharedFrames::Open()
{
	if (_view)
		return;

	LARGE_INTEGER f;
	QueryPerformanceFrequency(&f);
	_qpcFreq = f.QuadPart;

	wchar_t name[256];
	if (!GetEnvironmentVariableW(L"PIXE11_MF_MAPPING", name, _countof(name)))
	{
		lstrcpynW(name, DEFAULT_NAME, _countof(name));
	}

	wil::unique_hlocal_security_descriptor sd;
	if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(MAPPING_SDDL, SDDL_REVISION_1, wil::out_param_ptr<PSECURITY_DESCRIPTOR*>(sd), nullptr))
	{
		WINTRACE(L"SharedFrames: SDDL failed %u", GetLastError());
		return;
	}
	SECURITY_ATTRIBUTES sa{ sizeof(sa), sd.get(), FALSE };
	_map = CreateFileMappingW(INVALID_HANDLE_VALUE, &sa, PAGE_READWRITE, 0, TOTAL_SIZE, name);
	if (!_map)
	{
		WINTRACE(L"SharedFrames: CreateFileMapping '%s' failed %u", name, GetLastError());
		return;
	}
	_view = (BYTE*)MapViewOfFile(_map, FILE_MAP_ALL_ACCESS, 0, 0, 0);
	MEMORY_BASIC_INFORMATION mbi{};
	if (!_view || !VirtualQuery(_view, &mbi, sizeof(mbi)) || mbi.RegionSize < TOTAL_SIZE)
	{
		// an existing object of another size (ERROR_ALREADY_EXISTS ignores the size we asked for)
		WINTRACE(L"SharedFrames: mapping '%s' too small or unmappable", name);
		Close();
		return;
	}

	if (Get(OFF_MAGIC) != MAGIC || Get(OFF_VERSION) != VERSION)
	{
		ZeroMemory(_view, HEADER_SIZE);
		Set(OFF_TOTAL, TOTAL_SIZE);
		Set(OFF_HEADER, HEADER_SIZE);
		Set(OFF_SLOT_SIZE, SLOT_SIZE);
		Set(OFF_VERSION, VERSION);
		Set(OFF_MAGIC, MAGIC);
	}
	Set(OFF_SOURCE_PID, GetCurrentProcessId());
	if (_width)
	{
		SetRequest(_width, _height, Get(OFF_REQ_FPS));
	}
}

void SharedFrames::Close()
{
	if (_view)
	{
		UnmapViewOfFile(_view);
		_view = nullptr;
	}
	if (_map)
	{
		CloseHandle(_map);
		_map = nullptr;
	}
}

void SharedFrames::SetRequest(UINT32 width, UINT32 height, UINT32 fps)
{
	if (!width || !height || width > MAX_WIDTH || height > MAX_HEIGHT || (width & 1) || (height & 1))
	{
		width = height = 0; // not a size the buffer can carry: no-signal only
	}
	_width = width;
	_height = height;
	_fps = fps ? fps : 30;
	_haveLast = false;
	_servedLast = false;
	// frames already in the buffer were written before this (re)start: only later ones count as live
	_lastId = _view ? Get(OFF_FRAME_ID) : 0;
	if (width)
	{
		_last.resize((size_t)width * height * 3 / 2);
	}
	if (_view)
	{
		Set(OFF_REQ_FPS, fps);
		Set(OFF_REQ_H, height);
		Set(OFF_REQ_W, width);
	}
}

// Copies slot `slot` into _last when it holds a complete frame of the requested size whose id is `want`
// (or, with want == 0, any id other than the last one taken), and, with maxAge, written at most maxAge ago.
bool SharedFrames::TryCopy(UINT32 slot, UINT32 want, LONGLONG maxAge)
{
	if (slot >= SLOTS)
		return false;

	const UINT32 hdr = OFF_SLOTS + slot * SLOT_HDR;
	const UINT32 seq1 = Get(hdr);
	if (seq1 & 1)
		return false; // being written
	std::atomic_thread_fence(std::memory_order_acquire);

	const UINT32 width = Get(hdr + 4);
	const UINT32 height = Get(hdr + 8);
	const UINT32 id = Get(hdr + 12);
	const LONGLONG qpc = *(volatile LONGLONG*)(_view + hdr + 16);
	if (width != _width || height != _height)
		return false; // old size, or garbage
	if (want ? id != want : id == _lastId)
		return false;
	if (maxAge && Now() - qpc > maxAge)
		return false; // waited too long behind a burst: skip it rather than add delay

	const size_t size = (size_t)width * height * 3 / 2; // <= SLOT_SIZE: SetRequest bounds the size
	_scratch.resize(size);
	CopyMemory(_scratch.data(), _view + HEADER_SIZE + (size_t)slot * SLOT_SIZE, size);

	std::atomic_thread_fence(std::memory_order_acquire);
	if (Get(hdr) != seq1)
		return false; // the app rewrote the slot during the copy: keep the previous frame

	if (_haveLast && id > _lastId + 1)
	{
		Set(OFF_GAPS, Get(OFF_GAPS) + (id - _lastId - 1));
	}
	_last.swap(_scratch);
	_lastId = id;
	_haveLast = true;
	_servedLast = false;
	_lastQpc = qpc;
	return true;
}

// The app writes frame n into slot n % SLOTS. Serving frames in order (rather than always the latest)
// turns the ring into a jitter buffer: when the app's frames arrive in bursts, or the app and the client
// run at the same rate on different clocks, frames are neither skipped nor repeated. A frame that has waited
// more than 2.5 frame periods is skipped, so a burst never adds lasting delay.
void SharedFrames::TakeNext()
{
	const UINT32 newest = Get(OFF_FRAME_ID);
	if (_haveLast && newest > _lastId && newest - _lastId <= SLOTS)
	{
		const LONGLONG maxAge = _qpcFreq * 5 / (2 * _fps);
		for (UINT32 want = _lastId + 1; want <= newest; want++)
		{
			if (TryCopy(want % SLOTS, want, maxAge))
				return;
		}
	}
	TryCopy(Get(OFF_LATEST), 0, 0);
}

bool SharedFrames::Read(BYTE* nv12)
{
	if (!_view || !_width)
		return false;

	TakeNext();
	if (!_haveLast)
		return false;
	// stale when written over a second ago (a time in the future is garbage: treat it as stale too)
	const LONGLONG age = Now() - _lastQpc;
	if (age < -_qpcFreq / 10 || age * 1000 / _qpcFreq > STALE_AFTER_MS)
		return false;

	CopyMemory(nv12, _last.data(), _last.size());
	Set(OFF_SERVED, Get(OFF_SERVED) + 1);
	if (_servedLast)
	{
		Set(OFF_REPEATS, Get(OFF_REPEATS) + 1);
	}
	_servedLast = true;
	return true;
}
