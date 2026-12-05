#include "pch.h"
#include "Tools.h"
#include "FrameGenerator.h"

HRESULT FrameGenerator::RenderNoSignal(UINT width, UINT height, std::vector<BYTE>& nv12)
{
	RETURN_HR_IF(E_INVALIDARG, !width || !height || (width & 1) || (height & 1));

	wil::com_ptr_nothrow<IWICImagingFactory> wic;
	RETURN_IF_FAILED(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_ALL, IID_PPV_ARGS(&wic)));
	wil::com_ptr_nothrow<IWICBitmap> bitmap;
	RETURN_IF_FAILED(wic->CreateBitmap(width, height, GUID_WICPixelFormat32bppPBGRA, WICBitmapCacheOnDemand, &bitmap));

	wil::com_ptr_nothrow<ID2D1Factory> d2d;
	RETURN_IF_FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, IID_PPV_ARGS(&d2d)));
	D2D1_RENDER_TARGET_PROPERTIES props{};
	props.pixelFormat.format = DXGI_FORMAT_B8G8R8A8_UNORM;
	props.pixelFormat.alphaMode = D2D1_ALPHA_MODE_PREMULTIPLIED;
	wil::com_ptr_nothrow<ID2D1RenderTarget> target;
	RETURN_IF_FAILED(d2d->CreateWicBitmapRenderTarget(bitmap.get(), props, &target));

	wil::com_ptr_nothrow<IDWriteFactory> dwrite;
	RETURN_IF_FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED, __uuidof(IDWriteFactory), (IUnknown**)&dwrite));
	const float scale = height / 1080.0f;
	wil::com_ptr_nothrow<IDWriteTextFormat> title, line;
	RETURN_IF_FAILED(dwrite->CreateTextFormat(L"Segoe UI", nullptr, DWRITE_FONT_WEIGHT_SEMI_BOLD, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL, 96 * scale, L"", &title));
	RETURN_IF_FAILED(dwrite->CreateTextFormat(L"Segoe UI", nullptr, DWRITE_FONT_WEIGHT_NORMAL, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL, 36 * scale, L"", &line));
	for (auto f : { title.get(), line.get() })
	{
		RETURN_IF_FAILED(f->SetTextAlignment(DWRITE_TEXT_ALIGNMENT_CENTER));
		RETURN_IF_FAILED(f->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER));
	}
	wil::com_ptr_nothrow<ID2D1SolidColorBrush> white, grey;
	RETURN_IF_FAILED(target->CreateSolidColorBrush(D2D1::ColorF(0.93f, 0.93f, 0.93f), &white));
	RETURN_IF_FAILED(target->CreateSolidColorBrush(D2D1::ColorF(0.55f, 0.55f, 0.55f), &grey));

	const float w = (float)width, h = (float)height;
	target->BeginDraw();
	target->Clear(D2D1::ColorF(0.06f, 0.06f, 0.06f));
	const wchar_t* name = L"Pixe11";
	const wchar_t* hint = L"No video. Start the phone, webcam or image in the Pixe11 app.";
	target->DrawText(name, (UINT32)wcslen(name), title.get(), D2D1::RectF(0, 0, w, h * 0.92f), white.get());
	target->DrawText(hint, (UINT32)wcslen(hint), line.get(), D2D1::RectF(0, h * 0.12f, w, h), grey.get());
	RETURN_IF_FAILED(target->EndDraw());

	wil::com_ptr_nothrow<IWICBitmapLock> lock;
	RETURN_IF_FAILED(bitmap->Lock(nullptr, WICBitmapLockRead, &lock));
	UINT stride = 0, size = 0;
	WICInProcPointer pixels = nullptr;
	RETURN_IF_FAILED(lock->GetStride(&stride));
	RETURN_IF_FAILED(lock->GetDataPointer(&size, &pixels));
	nv12.resize((size_t)width * height * 3 / 2);
	return RGB32ToNV12(pixels, size, stride, width, height, nv12.data(), (ULONG)nv12.size(), width);
}
