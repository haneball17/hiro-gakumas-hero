from hiro.brain.tops import resolve_swap_names


def test_split_inside_owned_card_name():
    assert resolve_swap_names("ひ", "呼吸と紅葉ランニング+") == ("ひと呼吸", "紅葉ランニング+")


def test_keep_incoming_card_and_unresolved_names():
    assert resolve_swap_names("紅葉ランニング+", "ひと呼吸") == ("紅葉ランニング+", "ひと呼吸")
    assert resolve_swap_names("?", "未知と未知") == ("?", "未知と未知")
    assert resolve_swap_names("", "ひと呼吸") == ("", "ひと呼吸")
