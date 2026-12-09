"""TRON address validation and encoding."""

import hashlib

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _base58_decode(value: str) -> bytes:
    number = 0
    for char in value:
        number = number * 58 + BASE58_ALPHABET.index(char)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return b"\x00" * (len(value) - len(value.lstrip("1"))) + raw


def is_valid_tron_address(address: str) -> bool:
    """Check the TRON network prefix, length, and checksum."""
    if len(address) != 34 or not address.startswith("T"):
        return False
    try:
        decoded = _base58_decode(address)
    except ValueError:
        return False
    if len(decoded) != 25 or decoded[0] != 0x41:
        return False
    payload, checksum = decoded[:-4], decoded[-4:]
    expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return checksum == expected


def hex_to_address(value: str) -> str:
    """Convert a raw TRON or contract address to Base58Check."""
    try:
        raw = bytes.fromhex(value.removeprefix("0x"))
    except ValueError:
        return ""
    if len(raw) == 20:
        raw = b"\x41" + raw
    if len(raw) != 21 or raw[0] != 0x41:
        return ""
    payload = raw
    checksum = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    number = int.from_bytes(payload + checksum, "big")
    output = ""
    while number:
        number, remainder = divmod(number, 58)
        output = BASE58_ALPHABET[remainder] + output
    return "1" * (len(payload + checksum) - len((payload + checksum).lstrip(b"\0"))) + output
