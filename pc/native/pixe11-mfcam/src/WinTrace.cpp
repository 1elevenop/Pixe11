#include "pch.h"
#include "Tools.h"

// we don't use OutputDebugString because it's 100% crap, truncating, slow, etc.
// use WpfTraceSpy https://github.com/smourier/TraceSpy to see these traces (configure an ETW Provider with guid set to 964d4572-adb9-4f3a-8170-fcbecec27467)
static GUID GUID_WinTraceProvider = { 0x964d4572,0xadb9,0x4f3a,{0x81,0x70,0xfc,0xbe,0xce,0xc2,0x74,0x67} };

REGHANDLE _traceHandle = 0;

// Pixe11: when the PIXE11_MF_TRACE environment variable names a file, traces are appended to it too
// (in-process test harness; ETW sessions need admin)
static void TraceToFile(PCWSTR text)
{
	static wchar_t path[MAX_PATH] = L"";
	static int state = 0; // 0 unknown, 1 on, 2 off
	if (state == 0)
	{
		state = GetEnvironmentVariableW(L"PIXE11_MF_TRACE", path, MAX_PATH) ? 1 : 2;
	}
	if (state != 1)
		return;
	auto file = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_ALWAYS, 0, nullptr);
	if (file == INVALID_HANDLE_VALUE)
		return;
	auto utf8 = to_string(text) + "\r\n";
	DWORD written;
	WriteFile(file, utf8.c_str(), (DWORD)utf8.size(), &written, nullptr);
	CloseHandle(file);
}

HRESULT GetTraceId(GUID* pGuid)
{
	if (!pGuid)
		return E_INVALIDARG;

	*pGuid = GUID_WinTraceProvider;
	return S_OK;
}

ULONG WinTraceRegister()
{
	return EventRegister(&GUID_WinTraceProvider, nullptr, nullptr, &_traceHandle);
}

void WinTraceUnregister()
{
	auto h = _traceHandle;
	if (h)
	{
		_traceHandle = 0;
		EventUnregister(h);
	}
}

void WinTraceFormat(UCHAR level, ULONGLONG keyword, PCWSTR format, ...)
{
	WCHAR szTrace[2048];
	va_list args;
	va_start(args, format);
	// add '00000000:' before all traces
	StringCchPrintf(szTrace, (size_t)(9 + 1), L"%08X:", GetCurrentThreadId());
	StringCchVPrintfW(((LPWSTR)szTrace) + 9, _countof(szTrace) - 10, format, args);
	va_end(args);
	TraceToFile(szTrace);
	if (_traceHandle)
	{
		EventWriteString(_traceHandle, level, keyword, szTrace);
	}
}

void WinTraceFormat(UCHAR level, ULONGLONG keyword, PCSTR format, ...)
{
	CHAR szTrace[2048];
	va_list args;
	va_start(args, format);
	StringCchPrintfA(szTrace, (size_t)(9 + 1), "%08X:", GetCurrentThreadId());
	StringCchVPrintfA(((LPSTR)szTrace) + 9, _countof(szTrace) - 10, format, args);
	va_end(args);
	auto wide = to_wstring(szTrace);
	TraceToFile(wide.c_str());
	if (_traceHandle)
	{
		EventWriteString(_traceHandle, level, keyword, wide.c_str());
	}
}

void WinTrace(UCHAR level, ULONGLONG keyword, PCSTR string)
{
	if (!_traceHandle)
		return;

	EventWriteString(_traceHandle, level, keyword, to_wstring(string).c_str());
}

void WinTrace(UCHAR level, ULONGLONG keyword, PCWSTR string)
{
	TraceToFile(string);
	if (!_traceHandle)
		return;

	EventWriteString(_traceHandle, level, keyword, string);
}