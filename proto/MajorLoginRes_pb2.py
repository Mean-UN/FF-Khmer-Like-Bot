# -*- coding: utf-8 -*-
"""MajorLoginRes protobuf descriptor, including the supplied OB56 fields."""
from google.protobuf import descriptor_pb2 as _descriptor_pb2
from google.protobuf import descriptor_pool as _descriptor_pool
from google.protobuf import symbol_database as _symbol_database
from google.protobuf.internal import builder as _builder

_sym_db = _symbol_database.Default()
_F = _descriptor_pb2.FieldDescriptorProto
_fdp = _descriptor_pb2.FileDescriptorProto()
_fdp.name = "MajorLoginRes.proto"
_fdp.syntax = "proto3"

_main = _fdp.message_type.add()
_main.name = "MajorLoginRes"


def _field(msg, name, number, field_type, type_name=""):
    field = msg.field.add()
    field.name = name
    field.number = number
    field.label = _F.LABEL_OPTIONAL
    field.type = field_type
    if type_name:
        field.type_name = type_name


_strings = (
    ("lock_region", 2), ("noti_region", 3), ("ip_region", 4),
    ("agora_environment", 5), ("new_active_region", 6), ("token", 8),
    ("server_url", 10), ("tp_url", 16), ("ano_url", 18),
    ("ip_city", 19), ("ip_subdivision", 20), ("tp_url_2", 24),
)
_field(_main, "account_id", 1, _F.TYPE_INT64)
for _name, _number in _strings:
    _field(_main, _name, _number, _F.TYPE_STRING)
for _name, _number in (("ttl", 9),):
    _field(_main, _name, _number, _F.TYPE_INT32)
for _name, _number in (("emulator_score", 12), ("app_server_id", 17), ("kts", 21)):
    _field(_main, _name, _number, _F.TYPE_INT64)
for _name, _number in (("ak", 22), ("aiv", 23), ("auth", 27)):
    _field(_main, _name, _number, _F.TYPE_BYTES)
_field(_main, "blacklist", 13, _F.TYPE_MESSAGE, ".MajorLoginRes.BlacklistInfoRes")
_field(_main, "queue_info", 15, _F.TYPE_MESSAGE, ".MajorLoginRes.LoginQueueInfo")
_field(_main, "aux", 25, _F.TYPE_MESSAGE, ".MajorLoginRes.AuxInfo")

_blacklist = _main.nested_type.add()
_blacklist.name = "BlacklistInfoRes"
_field(_blacklist, "ban_reason", 1, _F.TYPE_INT32)
_field(_blacklist, "expire_duration", 2, _F.TYPE_INT64)
_field(_blacklist, "ban_time", 3, _F.TYPE_INT64)

_queue = _main.nested_type.add()
_queue.name = "LoginQueueInfo"
_field(_queue, "allow", 1, _F.TYPE_BOOL)
_field(_queue, "queue_position", 2, _F.TYPE_INT64)
_field(_queue, "need_wait_secs", 3, _F.TYPE_INT64)
_field(_queue, "queue_is_full", 4, _F.TYPE_BOOL)

_aux = _main.nested_type.add()
_aux.name = "AuxInfo"
_field(_aux, "region", 1, _F.TYPE_STRING)
for _number in range(2, 8):
    _field(_aux, f"f{_number}", _number, _F.TYPE_INT32)

DESCRIPTOR = _descriptor_pool.Default().AddSerializedFile(_fdp.SerializeToString())
_globals = globals()
_builder.BuildMessageAndEnumDescriptors(DESCRIPTOR, _globals)
_builder.BuildTopDescriptorsAndMessages(DESCRIPTOR, "proto.MajorLoginRes_pb2", _globals)
