from phonecam.sources import fit_size, parse_dshow_devices


def test_parse_dshow_device_list():
    msgs = ['"Integrated Camera"', '(video', ')', '', 'Alternative name "@device_pnp_x"',
            '"EyeX1"', '(video', ')', '"Microphone (Realtek)"', '(audio', ')',
            '"OBS Virtual Camera"', '(none', ')']
    assert parse_dshow_devices(msgs) == ["Integrated Camera", "EyeX1"]


def test_fit_size_keeps_aspect_in_multiples_of_four():
    assert fit_size(4000, 3000) == (1440, 1080)
    assert fit_size(802, 600) == (800, 600)
    assert fit_size(3, 3) == (4, 4)
