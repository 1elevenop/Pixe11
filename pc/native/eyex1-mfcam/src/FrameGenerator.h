#pragma once

// Draws the frame shown while the Pixe11 app sends no video (Direct2D on a WIC bitmap, CPU only),
// as tight NV12 (stride = width). Drawn once per negotiated size and cached by the stream.
class FrameGenerator
{
public:
	static HRESULT RenderNoSignal(UINT width, UINT height, std::vector<BYTE>& nv12);
};
