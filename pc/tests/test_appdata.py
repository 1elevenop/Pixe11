from phonecam import appdata


def test_new_folder_when_nothing_exists(tmp_path):
    assert appdata.data_dir(tmp_path) == tmp_path / "Pixe11"


def test_old_eyex1_folder_is_carried_over(tmp_path):
    (tmp_path / "EyeX1" / "presets").mkdir(parents=True)
    (tmp_path / "EyeX1" / "presets" / "Mine.json").write_text("{}")
    d = appdata.data_dir(tmp_path)
    assert (d / "presets" / "Mine.json").read_text() == "{}"
    assert not (tmp_path / "EyeX1").exists()


def test_existing_new_folder_wins(tmp_path):
    (tmp_path / "Pixe11").mkdir()
    (tmp_path / "EyeX1").mkdir()
    assert appdata.data_dir(tmp_path) == tmp_path / "Pixe11"
    assert (tmp_path / "EyeX1").exists()
