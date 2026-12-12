// pixe11mftest: loads pixe11mfcam.dll in-process (no Frame Server, no admin) and plays the Pixe11 app's part
// through a Local\ frame mapping (PIXE11_MF_MAPPING), then checks what the source serves:
//   - every format: no-signal before the app writes; the app's frames at the negotiated rate, no gaps;
//     no-signal again 1 s after the app stops
//   - untrusted input: a bad slot index, a slot being written (odd seq), and a frame of the wrong size are
//     never served
//   pixe11mftest <path\to\pixe11mfcam.dll> [frames=90]
// Exit code 0 when everything passes. Layout: pc/native/pixe11-mfcam/src/SharedFrames.h.
#include <windows.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mferror.h>
#include <atomic>
#include <cstdio>
#include <cwchar>
#include <thread>
#include <vector>
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfreadwrite.lib")
#pragma comment(lib, "mfuuid.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "winmm.lib")

static const CLSID CLSID_PIXE11_MF = { 0x31ce3e79,0xfa45,0x4445,{0xac,0x75,0xa9,0xc3,0xbe,0x13,0xbc,0x5b} };
typedef HRESULT(STDAPICALLTYPE* GetClassObjectFn)(REFCLSID, REFIID, LPVOID*);

// SharedFrames.h layout (version 1)
constexpr UINT32 HEADER_SIZE = 4096, SLOT_SIZE = 1920 * 1080 * 3 / 2, SLOTS = 4, TOTAL_SIZE = HEADER_SIZE + SLOTS * SLOT_SIZE;
enum : UINT32 { OFF_REQ_W = 20, OFF_REQ_H = 24, OFF_SERVED = 32, OFF_REPEATS = 36, OFF_GAPS = 40,
    OFF_LATEST = 52, OFF_FRAME_ID = 56, OFF_SLOTS = 64, SLOT_HDR = 32 };
constexpr BYTE APP_UV = 200; // the app's frames have UV = 200; the no-signal frame is grey (UV ~128)

static BYTE* g_view;
static volatile UINT32& U32(UINT32 off) { return *(volatile UINT32*)(g_view + off); }

// Writes one frame the way the app does: seq odd -> planes -> size/id/qpc -> seq even -> frame_id -> latest.
static void WriteFrame(UINT32 slot, UINT32 w, UINT32 h, UINT32 id)
{
    const UINT32 hdr = OFF_SLOTS + slot * SLOT_HDR;
    U32(hdr) = U32(hdr) + 1;
    BYTE* data = g_view + HEADER_SIZE + (size_t)slot * SLOT_SIZE;
    memset(data, 20 + id % 200, (size_t)w * h);
    memset(data + (size_t)w * h, APP_UV, (size_t)w * h / 2);
    U32(hdr + 4) = w;
    U32(hdr + 8) = h;
    U32(hdr + 12) = id;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    *(volatile LONGLONG*)(g_view + hdr + 16) = now.QuadPart;
    U32(hdr) = U32(hdr) + 1;
    U32(OFF_FRAME_ID) = id;
    U32(OFF_LATEST) = slot;
}

struct Reader
{
    IMFSourceReader* reader;
    UINT32 w, h;
    // reads one frame; returns 1 = app frame, 0 = no-signal, -1 = error
    int Read()
    {
        DWORD stream = 0, flags = 0;
        LONGLONG ts = 0;
        IMFSample* s = nullptr;
        HRESULT hr = reader->ReadSample(0, 0, &stream, &flags, &ts, &s);
        if (FAILED(hr) || !s) { wprintf(L"  ReadSample 0x%08X flags 0x%X\n", hr, flags); return -1; }
        IMFMediaBuffer* b = nullptr;
        int result = -1;
        if (SUCCEEDED(s->ConvertToContiguousBuffer(&b)))
        {
            BYTE* p = nullptr;
            DWORD max = 0, len = 0;
            if (SUCCEEDED(b->Lock(&p, &max, &len)))
            {
                if (len >= w * h * 3 / 2)
                {
                    result = p[(size_t)w * h] == APP_UV ? 1 : 0;
                }
                b->Unlock();
            }
            b->Release();
        }
        s->Release();
        return result;
    }
};

static int g_failures = 0;
static void Check(bool ok, const wchar_t* what)
{
    wprintf(L"  %-62s %s\n", what, ok ? L"PASS" : L"FAIL");
    if (!ok) g_failures++;
}

int wmain(int argc, wchar_t** argv)
{
    if (argc < 2) { wprintf(L"usage: pixe11mftest <pixe11mfcam.dll> [frames]\n"); return 2; }
    const int frames = argc > 2 ? _wtoi(argv[2]) : 90;
    setvbuf(stdout, nullptr, _IONBF, 0);
    timeBeginPeriod(1); // the writer thread sleeps 1 ms at a time

    // the app's side of the buffer: a Local\ name this test owns
    wchar_t name[64];
    swprintf_s(name, L"Local\\Pixe11MF_Test_%u", GetCurrentProcessId());
    SetEnvironmentVariableW(L"PIXE11_MF_MAPPING", name);
    HANDLE map = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, TOTAL_SIZE, name);
    g_view = map ? (BYTE*)MapViewOfFile(map, FILE_MAP_ALL_ACCESS, 0, 0, 0) : nullptr;
    if (!g_view) { wprintf(L"test mapping failed %u\n", GetLastError()); return 1; }

    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    MFStartup(MF_VERSION);
    HMODULE dll = LoadLibraryW(argv[1]);
    if (!dll) { wprintf(L"LoadLibrary failed %u\n", GetLastError()); return 1; }
    auto getClassObject = (GetClassObjectFn)GetProcAddress(dll, "DllGetClassObject");
    IClassFactory* factory = nullptr;
    IMFActivate* activate = nullptr;
    IMFMediaSource* source = nullptr;
    HRESULT hr = getClassObject(CLSID_PIXE11_MF, IID_PPV_ARGS(&factory));
    if (SUCCEEDED(hr)) hr = factory->CreateInstance(nullptr, IID_PPV_ARGS(&activate));
    if (SUCCEEDED(hr)) hr = activate->ActivateObject(IID_PPV_ARGS(&source));
    if (FAILED(hr)) { wprintf(L"creating the source failed 0x%08X\n", hr); return 1; }

    // Frame Server hands the source a sample allocator (UsesProvidedAllocator); play its part
    IMFSampleAllocatorControl* control = nullptr;
    IMFVideoSampleAllocatorEx* allocator = nullptr;
    if (SUCCEEDED(source->QueryInterface(IID_PPV_ARGS(&control))) &&
        SUCCEEDED(MFCreateVideoSampleAllocatorEx(IID_PPV_ARGS(&allocator))))
    {
        control->SetDefaultAllocator(0, allocator);
        allocator->Release();
        control->Release();
    }

    IMFSourceReader* reader = nullptr;
    hr = MFCreateSourceReaderFromMediaSource(source, nullptr, &reader);
    if (FAILED(hr)) { wprintf(L"MFCreateSourceReaderFromMediaSource 0x%08X\n", hr); return 1; }
    reader->SetStreamSelection(0, TRUE); // the stream starts deselected, as for Frame Server

    std::vector<IMFMediaType*> types;
    for (DWORD i = 0;; i++)
    {
        IMFMediaType* t = nullptr;
        if (FAILED(reader->GetNativeMediaType(0, i, &t))) break;
        types.push_back(t);
    }
    wprintf(L"%zu native media types\n", types.size());
    Check(types.size() == 4, L"4 types (NV12 1080p/720p x 30/60)");

    UINT32 nextId = 1;
    for (auto t : types)
    {
        GUID sub{};
        UINT32 w = 0, h = 0, num = 0, den = 1;
        t->GetGUID(MF_MT_SUBTYPE, &sub);
        MFGetAttributeSize(t, MF_MT_FRAME_SIZE, &w, &h);
        MFGetAttributeRatio(t, MF_MT_FRAME_RATE, &num, &den);
        const UINT32 fps = num / den;
        wprintf(L"NV12 %ux%u @%u\n", w, h, fps);
        Check(sub == MFVideoFormat_NV12, L"subtype is NV12");
        hr = reader->SetCurrentMediaType(0, nullptr, t);
        if (FAILED(hr)) { Check(false, L"SetCurrentMediaType"); continue; }
        Reader r{ reader, w, h };

        // nothing written at this size yet (the previous format's frames are the wrong size)
        int app = 0, err = 0;
        r.Read(); // the source reader hands back one sample it fetched before
        for (int i = 0; i < 5; i++) { int v = r.Read(); app += v == 1; err += v < 0; }
        Check(!err && !app, L"no-signal before the app writes this size");
        Check(U32(OFF_REQ_W) == w && U32(OFF_REQ_H) == h, L"source publishes the requested size");

        // the app writes at the requested rate
        std::atomic<bool> stop = false;
        std::thread writer([&] {
            LARGE_INTEGER f, t0, now;
            QueryPerformanceFrequency(&f);
            QueryPerformanceCounter(&t0);
            for (UINT32 n = 0; !stop; n++)
            {
                WriteFrame(nextId % SLOTS, w, h, nextId);
                nextId++;
                const LONGLONG due = t0.QuadPart + (LONGLONG)(n + 1) * f.QuadPart / fps;
                do { Sleep(1); QueryPerformanceCounter(&now); } while (now.QuadPart < due && !stop);
            }
        });
        Sleep(200);
        const UINT32 gaps0 = U32(OFF_GAPS), served0 = U32(OFF_SERVED);
        LARGE_INTEGER f, a, b;
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&a);
        app = err = 0;
        for (int i = 0; i < frames; i++) { int v = r.Read(); app += v == 1; err += v < 0; }
        QueryPerformanceCounter(&b);
        stop = true;
        writer.join();
        const double measured = (frames - 1) / ((double)(b.QuadPart - a.QuadPart) / f.QuadPart);
        const UINT32 gaps = U32(OFF_GAPS) - gaps0, served = U32(OFF_SERVED) - served0;
        wprintf(L"  %d/%d app frames, %.1f fps, %u served, %u gaps\n", app, frames, measured, served, gaps);
        Check(!err && app == frames, L"every frame is the app's while it writes");
        Check(measured > fps * 0.85 && measured < fps * 1.15, L"served at the negotiated rate");
        Check(gaps <= 1, L"no gaps (at most 1 from clock drift)");

        // the app stops: last frame repeats, then no-signal after 1 s
        Sleep(1200);
        app = err = 0;
        r.Read(); // fetched before the pause
        wchar_t seen[16] = L"";
        for (int i = 0; i < 5; i++) { int v = r.Read(); app += v == 1; err += v < 0; seen[i] = v == 1 ? L'A' : v == 0 ? L'-' : L'E'; }
        wprintf(L"  after the pause: %s (A = app frame, - = no-signal)\n", seen);
        Check(!err && !app, L"no-signal 1 s after the app stops");
    }

    // untrusted input, at the last format
    if (!types.empty())
    {
        UINT32 w = U32(OFF_REQ_W), h = U32(OFF_REQ_H);
        Reader r{ reader, w, h };
        wprintf(L"untrusted input at %ux%u\n", w, h);
        WriteFrame(nextId % SLOTS, w, h, nextId); nextId++;
        r.Read(); // fetched before the write
        Check(r.Read() == 1, L"a valid frame is served");
        WriteFrame(1, w / 2, h / 2, nextId++);      // wrong size
        U32(OFF_LATEST) = 7;                        // bad slot index
        U32(OFF_SLOTS + 0 * SLOT_HDR) |= 1;         // slot 0 "being written" forever
        Sleep(1200);
        int app = 0, err = 0;
        r.Read(); // fetched before the pause
        for (int i = 0; i < 5; i++) { int v = r.Read(); app += v == 1; err += v < 0; }
        Check(!err && !app, L"bad index / odd seq / wrong size: no-signal, no crash");
        U32(OFF_SLOTS + 0 * SLOT_HDR) += 1;         // back to even
        WriteFrame(nextId % SLOTS, w, h, nextId); nextId++;
        r.Read(); // fetched before the write
        Check(r.Read() == 1, L"recovers on the next valid frame");

        // a burst: 3 frames at once are served one per tick, in order, none skipped
        r.Read();
        UINT32 gaps0 = U32(OFF_GAPS);
        for (int i = 0; i < 3; i++) { WriteFrame(nextId % SLOTS, w, h, nextId); nextId++; }
        app = 0;
        for (int i = 0; i < 4; i++) app += r.Read() == 1;
        Check(app == 4 && U32(OFF_GAPS) == gaps0, L"a burst of 3 frames: served in order, no gap");

        // frames that waited longer than 2.5 frame periods are skipped, not served late
        r.Read();
        gaps0 = U32(OFF_GAPS);
        for (int i = 0; i < 3; i++) { WriteFrame(nextId % SLOTS, w, h, nextId); nextId++; }
        Sleep(200);
        WriteFrame(nextId % SLOTS, w, h, nextId); nextId++;
        r.Read(); r.Read();
        Check(U32(OFF_GAPS) - gaps0 == 3, L"old frames behind a burst are skipped (latency stays low)");
        wprintf(L"  counters: served %u, repeats %u, gaps %u\n", U32(OFF_SERVED), U32(OFF_REPEATS), U32(OFF_GAPS));
    }

    for (auto t : types) t->Release();
    reader->Release();
    source->Shutdown();
    source->Release();
    activate->Release();
    factory->Release();
    MFShutdown();
    wprintf(g_failures ? L"FAILED (%d)\n" : L"ALL PASS\n", g_failures);
    return g_failures ? 1 : 0;
}
