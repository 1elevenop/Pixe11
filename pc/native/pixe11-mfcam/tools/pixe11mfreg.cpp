// pixe11mfreg: registers the Pixe11 Media Foundation camera with Windows (MFCreateVirtualCamera, Windows 11).
//   pixe11mfreg install      System lifetime, all users; survives reboots (needs admin; the DLL must be registered)
//   pixe11mfreg uninstall    removes the System camera (needs admin)
//   pixe11mfreg hold <sec>   Session lifetime, current user, for <sec> seconds; for development, no admin
// Prints each HRESULT; exit code 0 on success.
#include <windows.h>
#include <mfapi.h>
#include <mfvirtualcamera.h>
#include <cstdio>
#include <cwchar>
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfsensorgroup.lib")
#pragma comment(lib, "ole32.lib")

static const wchar_t* CLSID_PIXE11_MF = L"{31CE3E79-FA45-4445-AC75-A9C3BE13BC5B}";
static const wchar_t* CAMERA_NAME = L"Pixe11";

static int Fail(const wchar_t* what, HRESULT hr)
{
    wprintf(L"%s failed 0x%08X\n", what, hr);
    return 1;
}

int wmain(int argc, wchar_t** argv)
{
    if (argc < 2)
    {
        wprintf(L"usage: pixe11mfreg install | uninstall | hold <seconds>\n");
        return 2;
    }
    const bool install = wcscmp(argv[1], L"install") == 0;
    const bool uninstall = wcscmp(argv[1], L"uninstall") == 0;
    const bool hold = wcscmp(argv[1], L"hold") == 0 && argc > 2;
    if (!install && !uninstall && !hold)
    {
        wprintf(L"unknown command\n");
        return 2;
    }
    const bool system = install || uninstall;

    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (FAILED(hr)) return Fail(L"CoInitializeEx", hr);
    hr = MFStartup(MF_VERSION);
    if (FAILED(hr)) return Fail(L"MFStartup", hr);

    int rc = 0;
    IMFVirtualCamera* cam = nullptr;
    hr = MFCreateVirtualCamera(MFVirtualCameraType_SoftwareCameraSource,
        system ? MFVirtualCameraLifetime_System : MFVirtualCameraLifetime_Session,
        system ? MFVirtualCameraAccess_AllUsers : MFVirtualCameraAccess_CurrentUser,
        CAMERA_NAME, CLSID_PIXE11_MF, nullptr, 0, &cam);
    wprintf(L"MFCreateVirtualCamera 0x%08X\n", hr);
    if (FAILED(hr))
    {
        rc = 1;
    }
    else if (uninstall)
    {
        hr = cam->Remove();
        wprintf(L"Remove 0x%08X\n", hr);
        rc = FAILED(hr) ? 1 : 0;
    }
    else
    {
        hr = cam->Start(nullptr);
        wprintf(L"Start 0x%08X\n", hr);
        fflush(stdout);
        rc = FAILED(hr) ? 1 : 0;
        if (hold && SUCCEEDED(hr))
        {
            Sleep((DWORD)_wtoi(argv[2]) * 1000);
            hr = cam->Remove();
            wprintf(L"Remove 0x%08X\n", hr);
        }
        // install: a System camera stays registered after this process exits; no Remove, no Shutdown
    }
    if (cam) cam->Release();
    MFShutdown();
    CoUninitialize();
    return rc;
}
