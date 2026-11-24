"""Binary model image, format v1: layout constants shared by the writer and the reader.

All integers are little-endian. The layout is specified in ``docs/model-image-format.md``;
change both together.
"""
import struct
from enum import IntEnum

MAGIC = b"FAIM"
VERSION = 1

# magic, version, header size, image size, crc32, section count, reserved,
# model id (string), source SHA-256, reserved
HEADER = struct.Struct("<4sHHIIHHI32s8x")
CRC_OFFSET = 12  # crc32 is computed over the whole image with this field zeroed

# Optional ECDSA P-256 signature appended after the image: raw r || s, 32 bytes each,
# big-endian, over the SHA-256 of the image bytes (header size field excludes it)
SIGNATURE_SIZE = 64

# kind, reserved, offset, size, count
SECTION = struct.Struct("<HHIII")

# parent, browse name, value, display text, display locale, description text,
# description locale, node class, type definition, reference type, value rank,
# data type, flags, reserved
NODE = struct.Struct("<IIIIIIIBBBbHBx")

# node, path, submodel id, table, policy, level, reserved
HDA = struct.Struct("<IIIIIB3x")

# mode, function, window, level count, levels[6], reserved, sample interval,
# retention of the aggregate rows, retention per level (raw + 6 levels)
POLICY = struct.Struct("<BBBB6s2xII7I")

# submodel, operation, method node, signature
BINDING = struct.Struct("<III8s")

NO_STRING = 0xFFFFFFFF   # string id of a None value
NO_INDEX = 0xFFFFFFFF    # no value / no policy / no sample interval
ABSENT = 0xFFFFFFFE      # retention slot of a level without a retention key
NO_LEVEL = 0xFF          # window of a sample-mode policy

FLAG_WRITABLE = 0x01
FLAG_PROPERTY = 0x02

VALUE_ARRAY = 0x01


class Section(IntEnum):
    STRINGS = 1
    NODES = 2
    VALUES = 3
    HDA = 4
    POLICIES = 5
    BINDINGS = 6


class NodeClassCode(IntEnum):
    OBJECT = 1      # OPC UA NodeClass values
    VARIABLE = 2
    METHOD = 4


class TypeDefinitionCode(IntEnum):
    NONE = 0
    FOLDER = 1
    BASE_OBJECT = 2
    PROPERTY = 3
    DATA_VARIABLE = 4


class ReferenceType(IntEnum):
    ORGANIZES = 1
    HAS_COMPONENT = 2
    HAS_PROPERTY = 3


class ValueTag(IntEnum):
    NULL = 0
    BOOLEAN = 1
    INT64 = 2
    DOUBLE = 3
    STRING = 4
    BYTES = 5
    DATETIME = 6       # OPC UA DateTime: 100 ns ticks since 1601-01-01 UTC
    LOCALIZED_TEXT = 7
    ARGUMENT = 8


# DataType attribute as the numeric id of the ns=0 DataType node
DATA_TYPE_IDS = {
    "Null": 0,
    "Boolean": 1,
    "Int16": 4,
    "UInt16": 5,
    "Int32": 6,
    "UInt32": 7,
    "Int64": 8,
    "UInt64": 9,
    "Float": 10,
    "Double": 11,
    "String": 12,
    "DateTime": 13,
    "ByteString": 15,
    "LocalizedText": 21,
    "Argument": 296,
}

# Level codes of the HDA table; index into the retention slots of a policy
LEVELS = ["raw", "1min", "5min", "10min", "15min", "1hour", "1day"]
