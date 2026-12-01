// eyex1mftest: loads eyex1mfcam.dll in-process (no Frame Server, no admin), lists its media types, then
// reads frames at each requested format and checks size, timestamps and pacing.
//   eyex1mftest <path\to\eyex1mfcam.dll> [frames=90]
// Exit code 0 when every format delivers frames of the right size at its frame rate (+-15%).
#include <windows.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mferror.h>
#include <cstdio>
#include <cwchar>
#include <vector>
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfreadwrite.lib")
#pragma comment(lib, "mfuuid.lib")
#pragma comment(lib, "ole32.lib")

static const CLSID CLSID_EYEX1_MF = { 0x31ce3e79,0xfa45,0x4445,{0xac,0x75,0xa9,0xc3,0xbe,0x13,0xbc,0x5b} };
typedef HRESULT(STDAPICALLTYPE* GetClassObjectFn)(REFCLSID, REFIID, LPVOID*);

static const wchar_t* SubtypeName(const GUID& g)
{
    if (g == MFVideoFormat_NV12) return L"NV12";
    if (g == MFVideoFormat_RGB32) return L"RGB32";
    return L"?";
}

int wmain(int argc, wchar_t** argv)
{
    if (argc < 2) { wprintf(L"usage: eyex1mftest <eyex1mfcam.dll> [frames]\n"); return 2; }
    const int frames = argc > 2 ? _wtoi(argv[2]) : 90;
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    MFStartup(MF_VERSION);

    HMODULE dll = LoadLibraryW(argv[1]);
    if (!dll) { wprintf(L"LoadLibrary failed %u\n", GetLastError()); return 1; }
    auto getClassObject = (GetClassObjectFn)GetProcAddress(dll, "DllGetClassObject");
    IClassFactory* factory = nullptr;
    HRESULT hr = getClassObject(CLSID_EYEX1_MF, IID_PPV_ARGS(&factory));
    if (FAILED(hr)) { wprintf(L"DllGetClassObject 0x%08X\n", hr); return 1; }
    IMFActivate* activate = nullptr;
    hr = factory->CreateInstance(nullptr, IID_PPV_ARGS(&activate));
    if (FAILED(hr)) { wprintf(L"CreateInstance 0x%08X\n", hr); return 1; }
    IMFMediaSource* source = nullptr;
    hr = activate->ActivateObject(IID_PPV_ARGS(&source));
    if (FAILED(hr)) { wprintf(L"ActivateObject 0x%08X\n", hr); return 1; }

    // Frame Server hands the source a sample allocator (the source says UsesProvidedAllocator);
    // a plain source reader doesn't, so play Frame Server's part with a CPU allocator.
    IMFSampleAllocatorControl* control = nullptr;
    IMFVideoSampleAllocatorEx* allocator = nullptr;
    if (SUCCEEDED(source->QueryInterface(IID_PPV_ARGS(&control))) &&
        SUCCEEDED(MFCreateVideoSampleAllocatorEx(IID_PPV_ARGS(&allocator))))
    {
        hr = control->SetDefaultAllocator(0, allocator);
        if (FAILED(hr)) { wprintf(L"SetDefaultAllocator 0x%08X\n", hr); return 1; }
        allocator->Release();
        control->Release();
    }

    IMFSourceReader* reader = nullptr;
    hr = MFCreateSourceReaderFromMediaSource(source, nullptr, &reader);
    if (FAILED(hr)) { wprintf(L"MFCreateSourceReaderFromMediaSource 0x%08X\n", hr); return 1; }

    // the source's stream starts deselected (as for Frame Server, which selects it explicitly)
    hr = reader->SetStreamSelection(0, TRUE);
    if (FAILED(hr)) { wprintf(L"SetStreamSelection 0x%08X\n", hr); return 1; }

    std::vector<IMFMediaType*> types;
    for (DWORD i = 0;; i++)
    {
        IMFMediaType* t = nullptr;
        if (FAILED(reader->GetNativeMediaType(0, i, &t))) break;
        types.push_back(t);
    }
    wprintf(L"%zu native media types\n", types.size());

    int failures = 0;
    for (auto t : types)
    {
        GUID sub{};
        UINT32 w = 0, h = 0, num = 0, den = 1;
        t->GetGUID(MF_MT_SUBTYPE, &sub);
        MFGetAttributeSize(t, MF_MT_FRAME_SIZE, &w, &h);
        MFGetAttributeRatio(t, MF_MT_FRAME_RATE, &num, &den);
        const double fps = (double)num / den;
        hr = reader->SetCurrentMediaType(0, nullptr, t);
        if (FAILED(hr)) { wprintf(L"%s %ux%u@%.0f SetCurrentMediaType 0x%08X\n", SubtypeName(sub), w, h, fps, hr); failures++; continue; }

        const DWORD expected = sub == MFVideoFormat_NV12 ? w * h * 3 / 2 : w * h * 4;
        int got = 0, badSize = 0;
        LONGLONG firstTs = -1, lastTs = 0;
        LARGE_INTEGER f, t0, t1;
        QueryPerformanceFrequency(&f);
        for (int n = 0; n < frames + 5; n++)
        {
            DWORD stream = 0, flags = 0;
            LONGLONG ts = 0;
            IMFSample* s = nullptr;
            hr = reader->ReadSample(0, 0, &stream, &flags, &ts, &s);
            if (FAILED(hr) || !s) { wprintf(L"ReadSample 0x%08X flags 0x%X\n", hr, flags); break; }
            if (n == 5) QueryPerformanceCounter(&t0); // skip warm-up frames
            if (n >= 5)
            {
                IMFMediaBuffer* b = nullptr;
                DWORD len = 0;
                if (SUCCEEDED(s->ConvertToContiguousBuffer(&b))) { b->GetCurrentLength(&len); b->Release(); }
                if (len < expected) badSize++;
                if (firstTs < 0) firstTs = ts;
                lastTs = ts;
                got++;
            }
            s->Release();
        }
        QueryPerformanceCounter(&t1);
        const double secs = (double)(t1.QuadPart - t0.QuadPart) / f.QuadPart;
        const double measured = got > 1 ? (got - 1) / secs : 0;
        const bool ok = got == frames && !badSize && measured > fps * 0.85 && measured < fps * 1.15 && lastTs > firstTs;
        wprintf(L"%-5s %4ux%-4u @%2.0f: %d frames, %.1f fps measured, size %s, ts span %.2f s -> %s\n",
            SubtypeName(sub), w, h, fps, got, measured, badSize ? L"WRONG" : L"ok", (lastTs - firstTs) / 1e7, ok ? L"PASS" : L"FAIL");
        fflush(stdout);
        if (!ok) failures++;
    }

    for (auto t : types) t->Release();
    reader->Release();
    source->Shutdown();
    source->Release();
    activate->Release();
    factory->Release();
    MFShutdown();
    wprintf(failures ? L"FAILED (%d)\n" : L"ALL PASS\n", failures);
    return failures ? 1 : 0;
}
