import json

import pytest

import settings
from settings import ConfigError


def test_required_thicknesses_and_guided_values(config):
    thicknesses = config["thicknesses"]
    assert set(thicknesses.keys()) == {"1", "1.5", "2", "3"}

    outer = {k: thicknesses[k]["feed_outer"] for k in thicknesses}
    assert outer == {"1": 1600.0, "1.5": 1400.0, "2": 1200.0, "3": 1100.0}

    inner = {k: thicknesses[k]["feed_inner"] for k in thicknesses}
    assert inner["3"] == 1000.0
    assert inner["1"] > inner["1.5"] > inner["2"] > inner["3"]

    for key, mode in thicknesses.items():
        assert mode["kerf"] == 1.0
        assert mode["pierce_delay_cut"] == 0.5
        assert 4.0 <= mode["lead_in"]["length"] <= 5.0
        assert 4.0 <= mode["lead_out"]["length"] <= 5.0
        assert mode["lead_in"]["type"] in ("arc", "tangent", "none")
        assert mode["lead_out"]["type"] in ("arc", "tangent", "none")

    assert thicknesses["3"]["drill_pierce_delay"] == 3.0
    assert thicknesses["3"]["drill_post_delay"] == 3.0
    assert thicknesses["1"]["drill_pierce_delay"] < thicknesses["2"]["drill_pierce_delay"] < 3.0


def test_common_gcode_parameters_present(config):
    header = "\n".join(config["header"])
    assert "G21" in header
    assert "G53 G90 G91.1 G40" in header
    assert "F1" in header
    assert "S500" in header
    assert "{filename}" in header

    assert config["post_processor"] == "Mach3 plasma no Z.scpost"
    assert config["line_numbers"]["start"] == 10
    assert config["line_numbers"]["step"] == 10
    commands = config["commands"]
    assert commands["pierce_on"] == "M03"
    assert commands["pierce_off"] == "M05"
    assert "G04 P" in commands["pause"]
    assert commands["program_end"] == "M05 M30"


def test_backward_compatibility_partial_config(tmp_path, config):
    partial = {
        "thicknesses": {
            "3": {
                "feed_outer": 777.0,
            }
        }
    }
    path = tmp_path / "partial.json"
    path.write_text(json.dumps(partial, ensure_ascii=False), encoding="utf-8")

    merged = settings.load_config(path)
    assert merged["thicknesses"]["3"]["feed_outer"] == 777.0
    # остальные поля подтянулись из встроенного config.json
    assert merged["thicknesses"]["3"]["feed_inner"] == config["thicknesses"]["3"]["feed_inner"]
    assert merged["thicknesses"]["3"]["kerf"] == config["thicknesses"]["3"]["kerf"]
    assert merged["thicknesses"]["1"]["feed_outer"] == 1600.0
    assert merged["header"] == config["header"]
    assert merged["commands"] == config["commands"]


def test_invalid_config_lead_type(tmp_path):
    bad = {"thicknesses": {"3": {"lead_in": {"type": "spiral", "length": 4.0}}}}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ConfigError):
        settings.load_config(path)


def test_invalid_config_negative_kerf(tmp_path):
    bad = {"thicknesses": {"3": {"kerf": -1.0}}}
    path = tmp_path / "bad_kerf.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ConfigError):
        settings.load_config(path)


def test_invalid_json(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        settings.load_config(path)


def test_normalize_thickness_and_lookup(config):
    assert settings.normalize_thickness_key(3) == "3"
    assert settings.normalize_thickness_key("3.0") == "3"
    assert settings.normalize_thickness_key("1,5") == "1.5"
    assert settings.get_thickness_settings(config, 1.5)["feed_outer"] == 1400.0
    with pytest.raises(ConfigError):
        settings.get_thickness_settings(config, 5)
    with pytest.raises(ConfigError):
        settings.normalize_thickness_key("abc")
    with pytest.raises(ConfigError):
        settings.normalize_thickness_key(0)


@pytest.mark.parametrize(
    "layer, expected",
    [
        ("DRILL", "drill"),
        ("drill_points", "drill"),
        ("POINT", "drill"),
        ("MARK", "drill"),
        ("КЕРНЕНИЕ", "drill"),
        ("Точки", "drill"),
        ("HOLE", "inner"),
        ("inner_cut", "inner"),
        ("ОТВЕРСТИЯ", "inner"),
        ("Внутренний", "inner"),
        ("OUTER", "outer"),
        ("КОНТУР", "outer"),
        ("НАРУЖУ", "outer"),
        ("Случайный слой", "none"),
        ("0", "none"),
        ("Defpoints", "none"),
    ],
)
def test_suggest_role(config, layer, expected):
    assert settings.suggest_role(layer, config) == expected


def test_role_labels_and_aliases(config):
    labels = settings.role_labels(config)
    assert labels == {
        "outer": "Наружу",
        "inner": "Внутрь",
        "drill": "Кернение",
        "none": "Не резать",
    }
    assert settings.role_from_label("Наружу", config) == "outer"
    assert settings.role_from_label("Внутрь", config) == "inner"
    assert settings.role_from_label("Кернение", config) == "drill"
    assert settings.role_from_label("Не резать", config) == "none"
    assert settings.role_from_label("outer", config) == "outer"
    assert settings.role_from_label("неизвестно", config) is None
