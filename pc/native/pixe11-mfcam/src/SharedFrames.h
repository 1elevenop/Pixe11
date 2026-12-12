#pragma once

// The frame buffer the Pixe11 app writes and this media source reads (layout: docs/superpowers/plans/
// 2026-11-30-mf-virtual-camera.md, "Shared buffer design"). The source creates it (it runs as LOCAL SERVICE
// in Frame Server; an unelevated app cannot create Global\ objects) and treats everything the app writes as
// untrusted. The layout version is part of the name.
namespace SharedFramesLayout
{
	constexpr UINT32 MAGIC = 'EYX2';
	constexpr UINT32 VERSION = 2;
	constexpr UINT32 HEADER_SIZE = 4096;
	constexpr UINT32 MAX_WIDTH = 1920;
	constexpr UINT32 MAX_HEIGHT = 1080;
	constexpr UINT32 SLOT_SIZE = MAX_WIDTH * MAX_HEIGHT * 3 / 2;
	constexpr UINT32 SLOTS = 4; // a ring: absorbs bursts of up to 3 frames from the app
	constexpr UINT32 TOTAL_SIZE = HEADER_SIZE + SLOTS * SLOT_SIZE;
	constexpr const wchar_t* DEFAULT_NAME = L"Global\\Pixe11MF_Frames_v2";

	// byte offsets of the u32 fields
	enum : UINT32
	{
		OFF_MAGIC = 0, OFF_VERSION = 4, OFF_TOTAL = 8, OFF_HEADER = 12, OFF_SLOT_SIZE = 16,
		OFF_REQ_W = 20, OFF_REQ_H = 24, OFF_REQ_FPS = 28,
		OFF_SERVED = 32, OFF_REPEATS = 36, OFF_GAPS = 40, OFF_SOURCE_PID = 44,
		OFF_APP_PID = 48, OFF_LATEST = 52, OFF_FRAME_ID = 56, // the app writes frame n into slot n % SLOTS
		OFF_SLOTS = 64, SLOT_HDR = 32, // per slot: seq, width, height, frame_id, then u64 qpc at +16 (write time)
	};
}

class SharedFrames
{
public:
	~SharedFrames() { Close(); }

	// Creates or opens the mapping. Failing is not fatal: the camera then shows no-signal.
	void Open();
	void Close();
	bool IsOpen() const { return _view != nullptr; }

	// The client negotiated a new type: publish it and forget the last frame (wrong size now).
	void SetRequest(UINT32 width, UINT32 height, UINT32 fps);

	// Copies the newest valid app frame (NV12, stride = width) into `nv12` (width*height*3/2 bytes).
	// Returns false when there is no live frame (none yet, or none new for over a second): show no-signal.
	bool Read(BYTE* nv12);

private:
	UINT32 Get(UINT32 offset) const;
	void Set(UINT32 offset, UINT32 value);
	bool TryCopy(UINT32 slot, UINT32 want, LONGLONG maxAge);
	void TakeNext();

	HANDLE _map = nullptr;
	BYTE* _view = nullptr;
	UINT32 _width = 0, _height = 0, _fps = 30;
	std::vector<BYTE> _last;     // last good frame at the requested size
	std::vector<BYTE> _scratch;  // copy target, swapped into _last when the copy was not torn
	bool _haveLast = false;
	UINT32 _lastId = 0;          // frame_id of _last
	bool _servedLast = false;    // _last was already served once (next serve of it is a repeat)
	LONGLONG _lastQpc = 0;       // when the app wrote _last (QPC is one clock for all processes)
	LONGLONG _qpcFreq = 0;
};
