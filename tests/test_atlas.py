"""Tests for the Dirac (Atlas) protobuf helpers."""

import atlas
from fakes import slot_names_reply


def test_active_slot_parsing():
    assert atlas.parse_active_slot(b"") == 0
    assert atlas.parse_active_slot(b"\x08\x02") == 2
    assert atlas.parse_active_slot(b"\x10\x01") == 0  # unexpected field: fall back to slot 0
    assert atlas.parse_active_slot(b"\x08\x03") == 3
    assert atlas.parse_active_slot(b"\x08\xc8\x01") == 200
    assert atlas.parse_active_slot(b"\x08\xc8") == 0  # cut off in the middle of the number


def test_slot_names_can_be_any_length_and_are_listed_by_slot_index():
    body = slot_names_reply({0: "4dB current", 1: "Movies", 2: "A much longer calibration name, 7 dB"})
    assert atlas.parse_slot_names(body) == {0: "4dB current", 1: "Movies", 2: "A much longer calibration name, 7 dB"}


def test_slots_come_out_by_index_whatever_order_the_processor_lists_them_in():
    assert atlas.parse_slot_names(slot_names_reply({2: "C", 0: "A", 1: "B"})) == {0: "A", 1: "B", 2: "C"}


def test_more_than_three_slots_and_slots_with_the_same_name_are_kept():
    body = slot_names_reply({0: "Movies", 1: "Movies", 2: "Music", 3: "Late night"})
    assert atlas.parse_slot_names(body) == {0: "Movies", 1: "Movies", 2: "Music", 3: "Late night"}


def test_slots_inside_an_outer_message_are_found():
    body = b"\x08\x01" + b"\x12" + bytes([len(slot_names_reply(["Movies"])) - 2]) + slot_names_reply(["Movies"])[2:]
    assert atlas.parse_slot_names(body) == {0: "Movies"}


def test_a_slot_name_with_control_characters_is_not_used():
    assert atlas.parse_slot_names(slot_names_reply(["Movies\x01"])) == {}


def test_slot_name_parsing_of_garbage_gives_nothing():
    assert atlas.parse_slot_names(b"") == {}
    assert atlas.parse_slot_names(b"\x00\x01\x02") == {}


def test_payloads_match_the_captured_bytes():
    assert [atlas.slot_payload(slot).hex() for slot in (0, 1, 2)] == ["1001", "08011001", "08021001"]
    assert atlas.slot_payload(3) == b"\x08\x03\x10\x01"
    assert atlas.slot_payload(200) == bytes.fromhex("08c8011001")  # an index over 127 takes two bytes
    assert atlas.FILTERING_ON == b"\x08\x01\x10\x01\x18\x01"
    assert atlas.FILTERING_OFF == b"\x10\x01\x18\x01"


def test_filtering_replies_captured_from_the_device():
    assert atlas.parse_filtering(bytes.fromhex("080110011801")) is True  # GetDiracFiltering, filtering on
    assert atlas.parse_filtering(b"") is False  # filtering off: every field is zero and left out
    assert atlas.parse_filtering(bytes.fromhex("0801")) is True  # GetDiracEnabled, on
    assert atlas.parse_filtering(bytes.fromhex("0800")) is False
    assert atlas.parse_filtering(bytes.fromhex("1001")) is False  # some other field first: not on


def test_slot_names_from_a_captured_reply():
    body = slot_names_reply(["4dB current", "2dB current", "6dB current"])
    assert atlas.parse_slot_names(body) == {0: "4dB current", 1: "2dB current", 2: "6dB current"}
