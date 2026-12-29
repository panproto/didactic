"""Translation between Python type hints and panproto theory sorts.

This module is the foundation of the metaclass pipeline (see
[didactic.models._meta][]). It classifies a Python annotation, names the
corresponding panproto sort, and produces an encoder/decoder pair that
maps between Python values and panproto's string-encoded constraint
values.

Module conventions
------------------
Every public function takes a *resolved* annotation; never a string,
never a deferred ``ForwardRef``. The metaclass is responsible for
resolving forward references through ``annotationlib.get_annotations``
before calling into this module.

Notes
-----
Container types (``tuple``, ``frozenset``, ``dict``) recurse to extract
their element-type sorts; the resulting "sort string" is a panproto-side
descriptor like ``"List Int"`` or ``"Map String String"`` that
``panproto.SchemaBuilder.constraint`` accepts.

See Also
--------
didactic.fields._fields : the FieldSpec layer that consumes these encoders.
didactic.models._meta : the metaclass that orchestrates field translation.
"""

# An ``items()`` over an ``Annotated``-stripped value whose type
# narrows to the wider ``object`` carve-out branch.
from __future__ import annotations

import enum
import json
import re
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import Decimal
from functools import reduce
from pathlib import PurePath
from types import EllipsisType, GenericAlias, NoneType, UnionType
from typing import (
    TYPE_CHECKING,
    Annotated,
    Literal,
    TypeAliasType,
    Union,
    cast,
    get_args,
    get_origin,
)
from uuid import UUID

from didactic.types._nested import NestedForm, NestedStorage, as_list, as_object

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from didactic.models._model import Model
    from didactic.models._storage import ModelStorage
    from didactic.types._nested import Node, Stored
    from didactic.types._typing import (
        Encoded,
        FieldValue,
        JsonObject,
        JsonValue,
        Opaque,
    )

# A theory-spec record contributed by a translation: a sort declaration
# or an operation declaration. The shape mirrors ``build_theory_spec``'s
# spec dicts (sorts/ops are JSON-serialisable maps).
type SpecRecord = dict[str, "JsonValue"]

# The widest annotation form ``classify`` accepts. Includes the nominal
# ``type`` (covering bare classes and pyright's special-cased parameterised
# generics like ``tuple[int, ...]`` and ``dict[str, int]``), PEP 604
# ``UnionType`` (``int | None``), which pyright does *not* narrow to
# ``type``, and PEP 695 ``TypeAliasType`` instances. ``typing.Annotated``
# values and ``typing.Union[...]`` are also accepted at runtime; callers
# that pass them rely on pyright's legacy structural acceptance of those
# forms or use ``cast`` at the boundary.
TypeForm = type | UnionType | TypeAliasType | GenericAlias

# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TypeTranslation:
    """The result of classifying a Python type hint.

    Parameters
    ----------
    sort
        The panproto sort name (e.g. ``"String"``, ``"List Int"``,
        ``"Maybe Decimal"``). Suitable for passing to
        ``panproto.SchemaBuilder.constraint(vertex_id, sort, value)``.
    encode
        Callable mapping a Python value to the panproto string-encoded form.
    decode
        Callable mapping a panproto string-encoded form back to Python.
    is_optional
        ``True`` if the original annotation was ``T | None``.
    inner_kind
        Coarse classification of the underlying Python type. One of:
        ``"scalar"``, ``"list"``, ``"set"``, ``"map"``, ``"tuple"``,
        ``"enum"``, ``"refinement"``.

    See Also
    --------
    classify : entry point that produces a TypeTranslation.
    """

    sort: str
    encode: Callable[[FieldValue], Encoded]
    decode: Callable[[Encoded], FieldValue]
    is_optional: bool = False
    inner_kind: str = "scalar"
    from_json: Callable[[JsonValue], FieldValue] = field(
        default_factory=lambda: _scalar_identity
    )
    """Re-coerce a JSON-decoded value back into the Python-native form.

    JSON's value space is a strict subset of Python's, so a value like
    ``datetime`` or ``Decimal`` becomes a string after :func:`json.dumps`.
    The encoder expects the original Python type, so during JSON loading
    we route the decoded value through ``from_json`` first.

    Default identity (``lambda v: v``) is correct for ``str``, ``int``,
    ``float``, ``bool``, and ``None``; values that JSON natively
    represents.
    """

    auxiliary_sorts: tuple[SpecRecord, ...] = ()
    """Extra sort declarations the parent Model's Theory must include.

    Populated by translations that generate auxiliary panproto sorts
    beyond the field's primary sort and whose shape is fixed once the
    field is classified: currently only the Model-ref recursive-alias
    translation, which contributes a closed sum sort plus optional
    ``List`` / ``Map`` helper sorts. Empty for every other translation,
    including the TaggedUnion translations, which supply
    :attr:`auxiliary_spec` instead. ``build_theory_spec`` merges what
    :meth:`resolve_auxiliary` returns by sort name (later duplicates
    dropped).
    """

    auxiliary_ops: tuple[SpecRecord, ...] = ()
    """Extra operation declarations the parent Model's Theory must include.

    The constructor operations of any auxiliary sum / list / map sort
    declared in :attr:`auxiliary_sorts`. Walked alongside the sorts
    in ``build_theory_spec``; deduped by op name.
    """

    auxiliary_spec: (
        Callable[[], tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]] | None
    ) = None
    """Recompute the auxiliary sorts and ops at Theory-build time.

    Set by translations whose auxiliary shape depends on state that can
    still change after the field is classified: the TaggedUnion paths,
    whose sum sort is one constructor per registered variant and whose
    registry is written by each variant's own class body. Classifying a
    union-typed field freezes nothing, so the provider is consulted when
    ``build_theory_spec`` runs instead, and the sum sort names whatever
    variants exist at that point.

    ``None`` for every other translation, whose auxiliary shape is fixed
    at classify time and lives in :attr:`auxiliary_sorts` /
    :attr:`auxiliary_ops`. Read both through :meth:`resolve_auxiliary`
    rather than the attributes.
    """

    to_wire: Callable[[Encoded], JsonValue] | None = None
    """Render a stored value's JSON form without decoding it.

    The result equals the JSON-safe form of ``decode(stored)``, which is
    what ``model_dump_json`` writes for the value inside a container, read
    straight out of the stored text. Set by the tagged-union translations,
    whose stored text is the variant's wire JSON, and by every container
    over one (``tuple[U, ...]``, ``U | None``, ``dict[str, U]``,
    ``frozenset[U]``, and their nestings), which apply the element's
    ``to_wire`` to each stored element. A union subtree is then dumped
    without decoding any of its Models.

    ``None`` for every other translation, whose JSON form comes from
    decoding the stored text. That includes a Model-ref recursive alias,
    whose decoded value drops the constructor tag its stored text carries.
    """

    from_wire: Callable[[JsonValue], Encoded] | None = None
    """Rebuild a value's stored text from the JSON form ``to_wire`` describes.

    The input is the JSON-safe form of a value that was validated when it
    was stored, so the stored text is rebuilt without constructing a Model
    or running a validator again, and a stored union value decodes in time
    proportional to its own fields rather than to its whole subtree. Set
    by the translations whose ``from_json`` would otherwise validate nested
    Models: the tagged unions, ``Embed`` and bare Model fields, and every
    container over one of them.

    ``None`` for every other translation, for which :meth:`encode_wire`
    composes ``encode`` with ``from_json``.
    """

    nested: NestedForm | None = None
    """How values convert to and from nodes, for a type that holds Models.

    A Model stores a field with a nested form as a node, which shares the
    storage of each embedded Model, and every other field as the text
    ``encode`` returns. Set by ``Embed`` and bare Model fields and by every
    container over one (``tuple[M, ...]``, ``M | None``, ``dict[str, M]``,
    ``frozenset[M]``, and their nestings), whose ``encode`` and ``decode``
    print and read the same nodes. ``None`` for every other translation,
    including the tagged unions, whose stored text is wire JSON to every
    depth.
    """

    def encode_wire(self, value: JsonValue) -> Encoded:
        """Return the stored text of a value given its JSON-safe form.

        Parameters
        ----------
        value
            The JSON-safe form of a previously validated value of this
            type, as ``model_dump_json`` renders it inside a container.

        Returns
        -------
        str
            The stored text ``encode`` produced for that value: from
            :attr:`from_wire` when it is set, and from ``encode`` applied
            to ``from_json(value)`` otherwise.

        Raises
        ------
        TypeError or ValueError
            If ``value`` does not have the wire shape of this type.
        """
        if self.from_wire is not None:
            return self.from_wire(value)
        return self.encode(self.from_json(value))

    def resolve_auxiliary(
        self,
    ) -> tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]:
        """Return the auxiliary sorts and ops to splice into the parent Theory.

        Returns
        -------
        tuple
            ``(sorts, ops)``, from :attr:`auxiliary_spec` when that
            provider is set and from the static :attr:`auxiliary_sorts` /
            :attr:`auxiliary_ops` attributes otherwise.
        """
        if self.auxiliary_spec is not None:
            return self.auxiliary_spec()
        return self.auxiliary_sorts, self.auxiliary_ops


class TypeNotSupportedError(TypeError):
    """Raised when a Python type cannot be translated to a panproto sort."""


# ---------------------------------------------------------------------------
# Scalar registry
# ---------------------------------------------------------------------------

# Each entry: (sort name, encoder, decoder, from_json).
# ``from_json`` re-coerces the JSON-decoded form back into the Python-native
# type the encoder expects. For types JSON represents natively
# (str/int/float/bool/None) this is the identity.


def _expected(sort: str, value: object) -> str:
    """Render the message of the ``TypeError`` a scalar adapter raises.

    The construction and JSON-loading paths turn that ``TypeError`` into
    a ``ValidationError`` entry of type ``type_error`` against the field,
    so a wrong-typed value is refused with its location under ``python
    -O`` as well as under a plain interpreter.
    """
    return f"expected {sort}, got {type(value).__name__}"


def _scalar_identity(v: JsonValue) -> FieldValue:
    """Identity function for scalars whose JSON form matches Python's.

    Only invoked on values whose runtime type is one of the scalar
    overlaps between ``JsonValue`` and ``FieldValue``: ``str``, ``int``,
    ``float``, ``bool``, or ``None``; anything else raises ``TypeError``.
    """
    if not (v is None or isinstance(v, (str, int, float, bool))):
        raise TypeError(_expected("a JSON scalar", v))
    return v


# Typed per-scalar encoders/decoders. Pyright's union inference is too
# wide on lambdas closed over ``FieldValue``; declaring each adapter
# with a narrow parameter type keeps the registry's value-type tuple
# precise.
def _enc_str(v: FieldValue) -> Encoded:
    if not isinstance(v, str):
        raise TypeError(_expected("str", v))
    return v


def _dec_str(s: Encoded) -> FieldValue:
    return s


def _enc_int(v: FieldValue) -> Encoded:
    if not isinstance(v, int) or isinstance(v, bool):
        raise TypeError(_expected("int", v))
    return str(v)


def _dec_int(s: Encoded) -> FieldValue:
    return int(s)


def _enc_float(v: FieldValue) -> Encoded:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise TypeError(_expected("float", v))
    return repr(float(v))


def _dec_float(s: Encoded) -> FieldValue:
    return float(s)


def _enc_bool(v: FieldValue) -> Encoded:
    if not isinstance(v, bool):
        raise TypeError(_expected("bool", v))
    return "true" if v else "false"


def _dec_bool(s: Encoded) -> FieldValue:
    return s == "true"


def _enc_bytes(v: FieldValue) -> Encoded:
    if not isinstance(v, bytes):
        raise TypeError(_expected("bytes", v))
    return v.hex()


def _dec_bytes(s: Encoded) -> FieldValue:
    return bytes.fromhex(s)


def _from_json_bytes(v: JsonValue) -> FieldValue:
    if not isinstance(v, str):
        raise TypeError(_expected("hex text for bytes", v))
    return bytes.fromhex(v)


def _enc_decimal(v: FieldValue) -> Encoded:
    if not isinstance(v, Decimal):
        raise TypeError(_expected("Decimal", v))
    return str(v)


def _dec_decimal(s: Encoded) -> FieldValue:
    return Decimal(s)


def _from_json_decimal(v: JsonValue) -> FieldValue:
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise TypeError(_expected("a number or text for Decimal", v))
    return Decimal(str(v))


def _enc_datetime(v: FieldValue) -> Encoded:
    if not isinstance(v, datetime):
        raise TypeError(_expected("datetime", v))
    return v.isoformat()


def _dec_datetime(s: Encoded) -> FieldValue:
    return datetime.fromisoformat(s)


def _from_json_datetime(v: JsonValue) -> FieldValue:
    if not isinstance(v, str):
        raise TypeError(_expected("ISO 8601 text for datetime", v))
    return datetime.fromisoformat(v)


def _enc_date(v: FieldValue) -> Encoded:
    if not isinstance(v, date):
        raise TypeError(_expected("date", v))
    return v.isoformat()


def _dec_date(s: Encoded) -> FieldValue:
    return date.fromisoformat(s)


def _from_json_date(v: JsonValue) -> FieldValue:
    if not isinstance(v, str):
        raise TypeError(_expected("ISO 8601 text for date", v))
    return date.fromisoformat(v)


def _enc_time(v: FieldValue) -> Encoded:
    if not isinstance(v, time):
        raise TypeError(_expected("time", v))
    return v.isoformat()


def _dec_time(s: Encoded) -> FieldValue:
    return time.fromisoformat(s)


def _from_json_time(v: JsonValue) -> FieldValue:
    if not isinstance(v, str):
        raise TypeError(_expected("ISO 8601 text for time", v))
    return time.fromisoformat(v)


def _enc_uuid(v: FieldValue) -> Encoded:
    if not isinstance(v, UUID):
        raise TypeError(_expected("UUID", v))
    return str(v)


def _dec_uuid(s: Encoded) -> FieldValue:
    return UUID(s)


def _from_json_uuid(v: JsonValue) -> FieldValue:
    if not isinstance(v, str):
        raise TypeError(_expected("UUID text", v))
    return UUID(v)


_SCALARS: dict[
    type,
    tuple[
        str,
        Callable[[FieldValue], Encoded],
        Callable[[Encoded], FieldValue],
        Callable[[JsonValue], FieldValue],
    ],
] = {
    str: ("String", _enc_str, _dec_str, _scalar_identity),
    int: ("Int", _enc_int, _dec_int, _scalar_identity),
    float: ("Float64", _enc_float, _dec_float, _scalar_identity),
    bool: ("Bool", _enc_bool, _dec_bool, _scalar_identity),
    bytes: ("Bytes", _enc_bytes, _dec_bytes, _from_json_bytes),
    Decimal: ("Decimal", _enc_decimal, _dec_decimal, _from_json_decimal),
    datetime: ("DateTime", _enc_datetime, _dec_datetime, _from_json_datetime),
    date: ("Date", _enc_date, _dec_date, _from_json_date),
    time: ("Time", _enc_time, _dec_time, _from_json_time),
    UUID: ("Uuid", _enc_uuid, _dec_uuid, _from_json_uuid),
}


def _is_scalar(typ: TypeForm) -> bool:
    if not isinstance(typ, type):
        return False
    cls = cast("type[object]", typ)
    if cls in _SCALARS:
        return True
    if issubclass(cls, PurePath):
        return True
    return _enum_kind(cls) is not None


def _scalar_translation(typ: type) -> TypeTranslation:
    cls = cast("type[object]", typ)
    if cls in _SCALARS:
        sort, enc, dec, from_json = _SCALARS[cls]
        return TypeTranslation(
            sort=sort,
            encode=enc,
            decode=dec,
            inner_kind="scalar",
            from_json=from_json,
        )
    if issubclass(cls, PurePath):
        return _path_translation(cls)
    enum_kind = _enum_kind(cls)
    if enum_kind is not None:
        return _enum_translation(cls, enum_kind)
    msg = f"Type {cls!r} is not a registered scalar."
    raise TypeNotSupportedError(msg)


def _path_translation(typ: type) -> TypeTranslation:
    """Translate ``pathlib.Path`` (and any ``PurePath`` subclass).

    Wire format is ``str(path)``; decoding restores the same subclass.
    """

    def enc(v: FieldValue) -> Encoded:
        if not isinstance(v, PurePath):
            msg = f"expected PurePath for Path field, got {type(v).__name__}"
            raise TypeError(msg)
        return str(v)

    def dec(s: Encoded) -> FieldValue:
        return cast("FieldValue", typ(s))

    def from_json(v: JsonValue) -> FieldValue:
        if not isinstance(v, str):
            msg = f"expected JSON string for Path field, got {type(v).__name__}"
            raise TypeError(msg)
        return cast("FieldValue", typ(v))

    return TypeTranslation(
        sort="Path",
        encode=enc,
        decode=dec,
        inner_kind="scalar",
        from_json=from_json,
    )


def _enum_kind(typ: type) -> Literal["str", "int"] | None:
    """Classify an Enum subclass as string- or integer-valued.

    Returns ``"str"`` for ``StrEnum`` (or any ``Enum`` whose member
    values are all ``str``), ``"int"`` for ``IntEnum`` (or any
    ``Enum`` whose member values are all ``int``), and ``None``
    otherwise (the enum is rejected at classify time, with a message
    that points to the supported shapes).
    """
    if not issubclass(typ, enum.Enum):
        return None
    if issubclass(typ, enum.StrEnum):
        return "str"
    if issubclass(typ, enum.IntEnum):
        return "int"
    members = list(typ)
    if not members:
        return None
    if all(isinstance(m.value, bool) for m in members):
        # ``bool`` is a subclass of ``int``; reject so the user
        # isn't surprised by True/False round-tripping as 1/0.
        return None
    if all(isinstance(m.value, str) for m in members):
        return "str"
    if all(isinstance(m.value, int) for m in members):
        return "int"
    return None


def _enum_translation(typ: type, kind: Literal["str", "int"]) -> TypeTranslation:
    """Translate an ``enum.Enum`` subclass as ``String`` or ``Int``.

    The wire format is the member's ``value`` (a ``str`` for
    ``StrEnum`` / string-valued enums, an ``int`` for ``IntEnum`` /
    int-valued enums). Decode reconstructs the member via
    ``EnumCls(value)``, raising ``ValueError`` if the value isn't a
    registered member.
    """
    sort = "String" if kind == "str" else "Int"
    enum_cls = cast("type[enum.Enum]", typ)

    def enc(v: FieldValue) -> Encoded:
        # Accept either an enum member or its raw value (matches
        # Pydantic; lets ``model_validate({"color": "red"})`` work
        # without the caller having to wrap in ``EnumCls(...)`` first).
        member: enum.Enum
        if isinstance(v, enum_cls):
            member = v
        else:
            try:
                member = enum_cls(v)
            except (ValueError, TypeError) as exc:
                msg = f"value {v!r} is not a member or value of {enum_cls.__name__}"
                raise TypeError(msg) from exc
        if kind == "str":
            return json.dumps(member.value)
        return json.dumps(int(member.value))

    def dec(s: Encoded) -> FieldValue:
        raw = json.loads(s)
        return cast("FieldValue", enum_cls(raw))

    def from_json(v: JsonValue) -> FieldValue:
        if kind == "str":
            if not isinstance(v, str):
                msg = (
                    f"expected JSON string for {enum_cls.__name__}, "
                    f"got {type(v).__name__}"
                )
                raise TypeError(msg)
        elif not isinstance(v, int) or isinstance(v, bool):
            msg = (
                f"expected JSON integer for {enum_cls.__name__}, got {type(v).__name__}"
            )
            raise TypeError(msg)
        return cast("FieldValue", enum_cls(v))

    return TypeTranslation(
        sort=sort,
        encode=enc,
        decode=dec,
        inner_kind="scalar",
        from_json=from_json,
    )


# ---------------------------------------------------------------------------
# Union / Optional handling
# ---------------------------------------------------------------------------


def _strip_optional(typ: TypeForm) -> tuple[TypeForm, bool]:
    """Peel a single ``T | None`` layer; return ``(inner, was_optional)``.

    The returned inner may itself be a union (``int | str``); the caller
    is responsible for classifying it via ``_classify_primitive_union``.
    """
    origin = get_origin(typ)
    if origin in {Union, UnionType}:
        non_none = [a for a in get_args(typ) if a is not NoneType]
        had_none = NoneType in get_args(typ)
        if had_none and len(non_none) == 1:
            return non_none[0], True
        if had_none and len(non_none) > 1:
            # rebuild the union without None via PEP 604 ``|``; the
            # ``X | Y`` operator is the only PEP-604-compliant way to
            # construct a ``UnionType`` from a runtime sequence. The
            # local lambda avoids ``operator.or_``'s partially-typed
            # typeshed stub.
            def _union(a: TypeForm, b: TypeForm) -> TypeForm:
                return cast("TypeForm", a | b)

            return reduce(_union, non_none), True
    return typ, False


# ---------------------------------------------------------------------------
# Union of primitive scalars
# ---------------------------------------------------------------------------


def _classify_primitive_union(args: tuple[TypeForm, ...]) -> TypeTranslation:
    """Classify a union whose every arm is a registered scalar.

    The encoded form is a JSON literal (``42``, ``"hello"``, ``1.5``); the
    decoder uses ``json.loads`` and dispatches on the resulting Python
    type. The synthesised sort name lists each arm's panproto sort in a
    canonical order so that equivalent unions produce the same sort.
    """
    arms: list[type] = []
    for arm in args:
        if not (isinstance(arm, type) and arm in _SCALARS):
            msg = (
                "didactic supports unions only when every arm is a registered "
                f"scalar; got arm {arm!r} in union {args!r}. Use a "
                "dx.TaggedUnion subclass for richer sums."
            )
            raise TypeNotSupportedError(msg)
        arms.append(arm)

    # canonical order: by sort name, deduplicated. Preserves runtime
    # behaviour while making ``int | str`` and ``str | int`` agree.
    arms_by_sort = {_SCALARS[a][0]: a for a in arms}
    sorted_sorts = sorted(arms_by_sort)
    sort = "Union " + " ".join(_paren(s) for s in sorted_sorts)

    def enc(v: FieldValue) -> Encoded:
        # bool is an int subclass; check it first so ``True`` doesn't
        # decode as ``1`` on the int arm.
        for arm in (bool, *(a for a in arms if a is not bool)):
            if arm in arms_by_sort.values() and isinstance(v, arm):
                return json.dumps(v if not isinstance(v, bytes) else v.hex())
        msg = f"value {v!r} did not match any arm of union {arms!r}"
        raise TypeError(msg)

    def dec(s: Encoded) -> FieldValue:
        loaded = json.loads(s)
        return _dispatch_union_arm(loaded, arms_by_sort)

    def from_json(value: JsonValue) -> FieldValue:
        return _dispatch_union_arm(value, arms_by_sort)

    return TypeTranslation(
        sort=sort,
        encode=enc,
        decode=dec,
        inner_kind="scalar",
        from_json=from_json,
    )


def _dispatch_union_arm(value: JsonValue, arms_by_sort: dict[str, type]) -> FieldValue:
    """Pick the union arm whose Python type matches ``value`` and decode."""
    arms = list(arms_by_sort.values())
    # bool first (subclass of int)
    if bool in arms and isinstance(value, bool):
        return value
    for arm in arms:
        if arm is bool:
            continue
        if isinstance(value, arm):
            # the matched scalar arm is a subset of FieldValue; the
            # union narrowing on ``value`` keeps it as JsonValue so we
            # cast at the boundary.
            return cast("FieldValue", value)
    msg = (
        f"value {value!r} (type {type(value).__name__}) did not match any "
        f"arm of union {arms!r}"
    )
    raise TypeError(msg)


# ---------------------------------------------------------------------------
# Recursive JSON-shaped type aliases
# ---------------------------------------------------------------------------

# A "JSON-shaped" recursive type alias is one whose ``__value__`` is built
# entirely from primitive scalars (str/int/float/bool/None), the
# JSON-compatible containers ``list[X]``/``tuple[X, ...]``/``dict[str, X]``,
# unions of these, and self-references (which appear as bare strings inside
# the alias body, e.g. ``list["JsonValue"]``). The motivating shape is::
#
#     type JsonValue = (
#         str | int | float | bool | None
#         | list["JsonValue"] | tuple["JsonValue", ...]
#         | dict[str, "JsonValue"]
#     )
#
# Such aliases are treated as opaque values of a single panproto sort
# named after the alias (``"JsonValue"`` in the example above). The
# encoded form is a JSON literal; the decoder is ``json.loads`` plus a
# recursive ``list -> tuple`` coercion so the result satisfies didactic's
# tuple-based ``FieldValue`` type. Recursive aliases that are NOT
# JSON-shaped (e.g. one that admits ``bytes`` or a non-Model class) are
# rejected with a clear error rather than silently accepted.

_JSON_PRIMITIVE_TYPES: frozenset[type] = frozenset({str, int, float, bool, NoneType})


def _arm_is_json_shape(arm: object, alias_name: str, alias_id: int, depth: int) -> bool:
    """Return True iff ``arm`` is a JSON-shaped type expression.

    Uses ``alias_name`` to recognise self-reference forward strings, and
    ``alias_id`` to recognise self-reference via ``TypeAliasType``
    identity. ``depth`` bounds recursion to guard against pathological
    nesting (e.g. mutual recursion not yet supported).
    """
    if depth > 64:
        return False
    if isinstance(arm, type) and arm in _JSON_PRIMITIVE_TYPES:
        return True
    if isinstance(arm, str) and arm == alias_name:
        return True
    if isinstance(arm, TypeAliasType) and id(arm) == alias_id:
        return True
    origin = get_origin(arm)
    args = get_args(arm)
    if origin is list:
        return len(args) == 1 and _arm_is_json_shape(
            args[0], alias_name, alias_id, depth + 1
        )
    if origin is tuple:
        return (
            len(args) == 2
            and args[1] is Ellipsis
            and _arm_is_json_shape(args[0], alias_name, alias_id, depth + 1)
        )
    if origin is dict:
        return (
            len(args) == 2
            and args[0] is str
            and _arm_is_json_shape(args[1], alias_name, alias_id, depth + 1)
        )
    if origin in {Union, UnionType}:
        return all(_arm_is_json_shape(a, alias_name, alias_id, depth + 1) for a in args)
    return False


def _has_self_reference(typ: object, alias_name: str, alias_id: int) -> bool:
    """Return True iff ``typ``'s structure references the alias by name or identity."""
    if isinstance(typ, str) and typ == alias_name:
        return True
    if isinstance(typ, TypeAliasType) and id(typ) == alias_id:
        return True
    args = get_args(typ)
    return any(
        a is not Ellipsis and _has_self_reference(a, alias_name, alias_id) for a in args
    )


def _coerce_lists_to_tuples(v: JsonValue) -> FieldValue:
    """Walk a JSON-decoded value, converting every ``list`` to ``tuple``.

    didactic's ``FieldValue`` is a tuple-based recursive type (no mutable
    ``list``); JSON-decode produces lists. This coercion bridges the two
    so that values flowing out of the JSON-shaped translation satisfy
    ``FieldValue`` immutability.
    """
    if isinstance(v, list):
        return tuple(_coerce_lists_to_tuples(item) for item in v)
    if isinstance(v, dict):
        return {k: _coerce_lists_to_tuples(val) for k, val in v.items()}
    # primitives pass through; bool/int/float/str/None are FieldValue leaves.
    return cast("FieldValue", v)


def _json_alias_translation(alias_name: str) -> TypeTranslation:
    """Build a TypeTranslation for a JSON-shaped recursive alias.

    The encoded form is ``json.dumps(value)`` (which natively converts
    tuples to JSON arrays). Decoding parses the JSON and coerces any
    decoded lists to tuples. ``from_json`` performs the same coercion
    on values that have already been JSON-decoded by an outer layer.
    """

    def enc(v: FieldValue) -> Encoded:
        # ``json.dumps`` raises ``TypeError`` for non-JSON-shaped values
        # (bytes, Decimal, Model instances, etc.). That's the right
        # behaviour: the alias declared the value space.
        return json.dumps(v)

    def dec(s: Encoded) -> FieldValue:
        return _coerce_lists_to_tuples(json.loads(s))

    def from_json(v: JsonValue) -> FieldValue:
        return _coerce_lists_to_tuples(v)

    return TypeTranslation(
        sort=alias_name,
        encode=enc,
        decode=dec,
        inner_kind="scalar",
        from_json=from_json,
    )


# ---------------------------------------------------------------------------
# Model-ref recursive type aliases (closed sum sort)
# ---------------------------------------------------------------------------

# A "Model-ref recursive alias" is a recursive type alias whose arms
# include at least one ``dx.Model`` subclass alongside the JSON-shape
# allow-list (primitive scalars, list/tuple/dict containers,
# self-references). The motivating shape is::
#
#     class Heading(dx.Model):
#         text: str
#
#     type Component = (
#         str | int | Heading
#         | list["Component"] | dict[str, "Component"]
#     )
#
# These translate to a panproto-native closed sum sort. The metaclass
# emits a ``Structural`` sort named after the alias whose
# ``SortClosure`` is ``Closed`` against one ``Operation`` per arm:
#
#     Component_str(v: Component_str_value) -> Component
#     Component_int(v: Component_int_value) -> Component
#     Component_heading(v: Heading) -> Component
#     Component_list(v: Component_List) -> Component
#     Component_dict(v: Component_Map) -> Component
#
# ``Term::Case`` over the resulting sort is exhaustiveness-checked by
# panproto-gat. Wire format is a single-key JSON object whose key is
# the constructor name (matches the panproto term-of-closed-sort
# encoding); see :func:`_alias_sum_translation` for the encoder.

# Container payload sorts are Val-kinded with ``Str`` payloads in this
# release (Phase A of the plan). Phase B promotes them to parametric
# structural sorts shared with non-alias list/dict fields.

_PRIMITIVE_TAGS: dict[type, str] = {
    str: "str",
    int: "int",
    float: "float",
    bool: "bool",
    type(None): "none",
}


@dataclass(frozen=True, slots=True)
class _AliasSignature:
    """Structured summary of a Model-ref recursive alias's arm set."""

    model_arms: tuple[type, ...]
    primitives: frozenset[type]
    has_list: bool
    has_tuple: bool
    has_dict: bool


def _arm_is_model_or_json_shape(
    arm: object,
    alias_name: str,
    alias_id: int,
    depth: int,
    model_arms_out: list[type],
) -> bool:
    """Predicate for the wider Model-ref allow-list.

    Same as :func:`_arm_is_json_shape` but also admits ``dx.Model``
    subclasses; each Model class encountered is appended (deduped by
    identity) to ``model_arms_out`` so the caller can build the
    constructor-name table without a second walk.
    """
    if depth > 64:
        return False
    if isinstance(arm, type):
        if arm in _JSON_PRIMITIVE_TYPES:
            return True
        if _is_model_class(arm):
            if arm not in model_arms_out:
                model_arms_out.append(arm)
            return True
    if isinstance(arm, str) and arm == alias_name:
        return True
    if isinstance(arm, TypeAliasType) and id(arm) == alias_id:
        return True
    origin = get_origin(arm)
    args = get_args(arm)
    if origin is list:
        return len(args) == 1 and _arm_is_model_or_json_shape(
            args[0], alias_name, alias_id, depth + 1, model_arms_out
        )
    if origin is tuple:
        return (
            len(args) == 2
            and args[1] is Ellipsis
            and _arm_is_model_or_json_shape(
                args[0], alias_name, alias_id, depth + 1, model_arms_out
            )
        )
    if origin is dict:
        return (
            len(args) == 2
            and args[0] is str
            and _arm_is_model_or_json_shape(
                args[1], alias_name, alias_id, depth + 1, model_arms_out
            )
        )
    if origin in {Union, UnionType}:
        return all(
            _arm_is_model_or_json_shape(
                a, alias_name, alias_id, depth + 1, model_arms_out
            )
            for a in args
        )
    return False


def _is_model_class(cls: type) -> bool:
    """Return True iff ``cls`` is a ``dx.Model`` subclass.

    Imports ``Model`` lazily to avoid an import cycle (``models._model``
    indirectly imports the types module).
    """
    from didactic.models._model import Model  # noqa: PLC0415

    return issubclass(cls, Model)


def _collect_alias_signature(alias: TypeAliasType) -> _AliasSignature:
    """Walk a recursive Model-ref alias, return its arm signature.

    Assumes the alias has already passed
    :func:`_arm_is_model_or_json_shape`; the returned signature is
    well-formed.
    """
    model_arms: list[type] = []
    primitives: set[type] = set()
    flags = {"list": False, "tuple": False, "dict": False}
    aname = alias.__name__
    aid = id(alias)

    def walk(arm: object, depth: int) -> None:
        if depth > 64:
            return
        if isinstance(arm, type):
            if arm in _JSON_PRIMITIVE_TYPES:
                primitives.add(arm)
                return
            if _is_model_class(arm):
                if arm not in model_arms:
                    model_arms.append(arm)
                return
        if isinstance(arm, str) and arm == aname:
            return
        if isinstance(arm, TypeAliasType) and id(arm) == aid:
            return
        origin = get_origin(arm)
        args = get_args(arm)
        if origin is list:
            flags["list"] = True
            walk(args[0], depth + 1)
            return
        if origin is tuple:
            flags["tuple"] = True
            walk(args[0], depth + 1)
            return
        if origin is dict:
            flags["dict"] = True
            walk(args[1], depth + 1)
            return
        if origin in {Union, UnionType}:
            for a in args:
                walk(a, depth + 1)

    walk(alias.__value__, 0)
    return _AliasSignature(
        model_arms=tuple(model_arms),
        primitives=frozenset(primitives),
        has_list=flags["list"],
        has_tuple=flags["tuple"],
        has_dict=flags["dict"],
    )


def _model_arm_tag(cls: type) -> str:
    """Build the constructor tag fragment for a Model arm.

    Lower-cases the class name and strips any leading underscores
    (which conventionally mark test-only or private classes and
    shouldn't bleed into the on-wire constructor name).
    """
    return cls.__name__.lstrip("_").lower()


def _alias_constructor_table(
    alias_name: str, sig: _AliasSignature
) -> dict[str, type | str]:
    """Map constructor tag (e.g. ``Component_int``) to its arm dispatch key.

    For primitive arms the value is the Python ``type`` (used for
    instance-checking on encode and value identity on decode). For
    Model arms it's the Model class. For container arms the value is
    a marker string (``"list"``, ``"tuple"``, ``"dict"``) so the
    encoder can branch.
    """
    table: dict[str, type | str] = {}
    for typ in sig.primitives:
        table[f"{alias_name}_{_PRIMITIVE_TAGS[typ]}"] = typ
    for cls in sig.model_arms:
        tag = f"{alias_name}_{_model_arm_tag(cls)}"
        if tag in table:
            msg = (
                f"alias {alias_name!r} has two Model arms whose lowercased "
                f"names collide on constructor tag {tag!r}; rename one of the "
                "Model classes or use a wrapper subclass."
            )
            raise TypeNotSupportedError(msg)
        table[tag] = cls
    if sig.has_list:
        table[f"{alias_name}_list"] = "list"
    if sig.has_tuple:
        table[f"{alias_name}_tuple"] = "tuple"
    if sig.has_dict:
        table[f"{alias_name}_dict"] = "dict"
    return table


def _sum_sort_record(sum_name: str, constructor_names: list[JsonValue]) -> SpecRecord:
    """Build the Sort record for a sum sort, naming its constructors.

    Parameters
    ----------
    sum_name
        The sum sort's name: a ``TaggedUnion`` root's class name, or a
        Model-ref recursive alias's name.
    constructor_names
        Every per-arm constructor op name, in declaration order.

    Returns
    -------
    dict
        A ``Structural`` sort with an ``Open`` closure and a
        ``constructors`` key listing the arms.

    Notes
    -----
    The closure is ``Open`` even though the constructor set is exactly
    known, because panproto reads ``Closed`` as a claim didactic cannot
    make. A closed sort's constructors are the *only* ways to build an
    inhabitant, checked by ``typecheck_theory``: no operation outside
    the list may output that sort. A field typed as the union emits an
    accessor that does exactly that, so ``p(holder)`` would be a term of
    the sum sort built by no constructor, and a match over it would not
    be exhaustive. Declaring ``Closed`` alongside the accessor made
    every Theory carrying a union-typed field fail that check.

    The constructor list is what didactic actually consumes, in
    ``didactic.synthesis``, so it moves to a ``constructors`` key.
    panproto ignores keys it does not know, the same way it already
    ignores ``discriminator``.
    """
    return {
        "name": sum_name,
        "params": [],
        "kind": "Structural",
        "closure": "Open",
        "constructors": constructor_names,
    }


def _alias_aux_spec(
    alias_name: str, table: dict[str, type | str], sig: _AliasSignature
) -> tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]:
    """Build the auxiliary sort/op records for the alias's Theory.

    Returns
    -------
    tuple
        ``(sorts, ops)`` lists of plain dicts shaped for
        :func:`build_theory_spec`'s consumption. Each constructor op
        targets the alias's primary sum sort, and the sum sort lists
        every constructor name under ``constructors``.

    Notes
    -----
    The closure is ``Open``, and the constructor list travels in a
    ``constructors`` metadata key instead. See
    :func:`_sum_sort_record` for why.
    """
    constructor_names: list[JsonValue] = list(table)
    sorts: list[SpecRecord] = [_sum_sort_record(alias_name, constructor_names)]
    ops: list[SpecRecord] = []
    # primitive constructors take a Val-Str-kinded arg and produce the sum sort
    for typ in sig.primitives:
        tag = f"{alias_name}_{_PRIMITIVE_TAGS[typ]}"
        arg_sort = f"{alias_name}__{_PRIMITIVE_TAGS[typ]}_value"
        sorts.append(
            {
                "name": arg_sort,
                "params": [],
                "kind": {"Val": _value_kind_for_primitive(typ)},
                "closure": "Open",
            }
        )
        ops.append(
            {
                "name": tag,
                "inputs": [["v", arg_sort, "No"]],
                "output": alias_name,
            }
        )
    # Model constructors take the Model's primary sort directly.
    for cls in sig.model_arms:
        tag = f"{alias_name}_{_model_arm_tag(cls)}"
        ops.append(
            {
                "name": tag,
                "inputs": [["v", cls.__name__, "No"]],
                "output": alias_name,
            }
        )
    # Container constructors share a Val-Str helper sort per container shape.
    if sig.has_list or sig.has_tuple:
        helper = f"{alias_name}__list_value"
        sorts.append(
            {
                "name": helper,
                "params": [],
                "kind": {"Val": "Str"},
                "closure": "Open",
            }
        )
        if sig.has_list:
            ops.append(
                {
                    "name": f"{alias_name}_list",
                    "inputs": [["v", helper, "No"]],
                    "output": alias_name,
                }
            )
        if sig.has_tuple:
            ops.append(
                {
                    "name": f"{alias_name}_tuple",
                    "inputs": [["v", helper, "No"]],
                    "output": alias_name,
                }
            )
    if sig.has_dict:
        helper = f"{alias_name}__dict_value"
        sorts.append(
            {
                "name": helper,
                "params": [],
                "kind": {"Val": "Str"},
                "closure": "Open",
            }
        )
        ops.append(
            {
                "name": f"{alias_name}_dict",
                "inputs": [["v", helper, "No"]],
                "output": alias_name,
            }
        )
    return tuple(sorts), tuple(ops)


_PRIMITIVE_VALUE_KIND: dict[type, str] = {
    str: "Str",
    int: "Int",
    float: "Float",
    bool: "Bool",
    type(None): "Null",
}


def _value_kind_for_primitive(typ: type) -> str:
    """Map a primitive Python type to its panproto ``ValueKind`` variant."""
    return _PRIMITIVE_VALUE_KIND[typ]


def _alias_sum_translation(alias: TypeAliasType) -> TypeTranslation:
    """Build a TypeTranslation for a Model-ref recursive alias.

    Encoded form is a single-key JSON object whose key is the
    constructor name (e.g. ``"Component_heading"``) and whose value
    is the constructor's payload (a primitive, a Model dump-dict,
    or a JSON array / object of inner-encoded values for the
    container constructors). The translation also exposes
    :attr:`TypeTranslation.auxiliary_sorts` and ``auxiliary_ops``
    so :func:`build_theory_spec` can splice the alias's sum sort
    and constructor ops into the parent Model's Theory.
    """
    alias_name = alias.__name__
    sig = _collect_alias_signature(alias)
    table = _alias_constructor_table(alias_name, sig)
    aux_sorts, aux_ops = _alias_aux_spec(alias_name, table, sig)

    # tag-by-Python-type for the encoder; primitives take precedence
    # over Models (a Model that happens to subclass int would still
    # round-trip via the int constructor, by design).
    primitive_tag_by_type = {
        typ: f"{alias_name}_{_PRIMITIVE_TAGS[typ]}" for typ in sig.primitives
    }
    model_tag_by_class = {
        cls: f"{alias_name}_{_model_arm_tag(cls)}" for cls in sig.model_arms
    }

    def encode_one(value: object, seen: set[int]) -> JsonValue:
        if id(value) in seen:
            msg = (
                f"alias {alias_name!r} value graph contains a cycle through "
                f"object id={id(value)}; cycle support is out of scope for "
                "this release."
            )
            raise ValueError(msg)
        seen = seen | {id(value)}
        # bool is an int subclass; check it before int.
        if isinstance(value, bool) and bool in primitive_tag_by_type:
            return {primitive_tag_by_type[bool]: value}
        if value is None and type(None) in primitive_tag_by_type:
            return {primitive_tag_by_type[type(None)]: None}
        if isinstance(value, str) and str in primitive_tag_by_type:
            return {primitive_tag_by_type[str]: value}
        if isinstance(value, int) and int in primitive_tag_by_type:
            return {primitive_tag_by_type[int]: value}
        if isinstance(value, float) and float in primitive_tag_by_type:
            return {primitive_tag_by_type[float]: value}
        for cls, tag in model_tag_by_class.items():
            if isinstance(value, cls):
                # ``to_wire_dict`` is the JSON object ``model_dump_json``
                # prints, so nested ``tuple[Embed[T], ...]`` /
                # ``dict[str, Embed[T]]`` / nested-Model structures inside
                # the variant get the JSON-safe walk that ``model_dump``
                # alone skips, read from storage without decoding them.
                model_value = cast("Model", value)
                return cast("JsonValue", {tag: model_value.to_wire_dict()})
        # Sequence values: prefer the ``tuple`` constructor when the
        # alias declares one, even for Python ``list`` input. This
        # keeps storage canonical (round-tripping a Python list and
        # re-encoding produces the same constructor name as if it had
        # been a tuple to begin with), matching the tuple-based
        # ``FieldValue`` invariant.
        if isinstance(value, (tuple, list)) and sig.has_tuple:
            seq = cast("tuple[FieldValue, ...] | list[FieldValue]", value)
            inner: list[JsonValue] = [encode_one(item, seen) for item in seq]
            return {f"{alias_name}_tuple": inner}
        if isinstance(value, list) and sig.has_list:
            lst = cast("list[FieldValue]", value)
            inner = [encode_one(item, seen) for item in lst]
            return {f"{alias_name}_list": inner}
        if isinstance(value, tuple) and sig.has_list:
            # Alias declares only ``list[X]`` but the user constructed
            # with a tuple: route through the list constructor so the
            # alias's declared constructor space is honoured.
            tup_for_list = cast("tuple[FieldValue, ...]", value)
            inner = [encode_one(item, seen) for item in tup_for_list]
            return {f"{alias_name}_list": inner}
        if isinstance(value, dict) and sig.has_dict:
            mapping = cast("dict[str, FieldValue]", value)
            inner_obj: dict[str, JsonValue] = {
                k: encode_one(v, seen) for k, v in mapping.items()
            }
            return {f"{alias_name}_dict": inner_obj}
        msg = (
            f"value of type {type(cast('Opaque', value)).__name__} does not "
            f"match any arm of alias {alias_name!r}; expected one of "
            f"{sorted(table)}."
        )
        raise TypeError(msg)

    def decode_one(payload: JsonValue, *, stored: bool) -> FieldValue:
        # ``stored`` marks a payload read back out of ``_storage``: its
        # Model arms were validated when they were encoded, so they are
        # rebuilt from their wire dicts rather than validated again.
        if not isinstance(payload, dict):
            msg = (
                f"alias {alias_name!r} payload must be a single-key dict "
                f"tagged by constructor; got {type(payload).__name__}."
            )
            raise TypeError(msg)
        if len(payload) != 1:
            msg = (
                f"alias {alias_name!r} payload must have exactly one "
                f"constructor key; got keys {sorted(payload)!r}."
            )
            raise ValueError(msg)
        ((tag, body),) = payload.items()
        if tag not in table:
            msg = (
                f"alias {alias_name!r} payload uses unknown constructor "
                f"{tag!r}; expected one of {sorted(table)!r}."
            )
            raise ValueError(msg)
        target = table[tag]
        if isinstance(target, type):
            if target in _JSON_PRIMITIVE_TYPES:
                # primitive arm; payload is the literal value
                return cast("FieldValue", body)
            # Model arm; route through ``model_validate_json`` so the
            # variant's per-field ``from_json`` callables run (e.g.
            # list -> tuple coercion for nested ``tuple[T, ...]`` fields,
            # ISO-string -> datetime for nested datetime fields).
            model_cls = cast("type[Model]", target)
            if not stored:
                return model_cls.model_validate_json(json.dumps(body))
            if not isinstance(body, dict):
                msg = (
                    f"alias {alias_name!r} constructor {tag!r} payload must "
                    f"be a JSON object; got {type(body).__name__}."
                )
                raise TypeError(msg)
            return model_cls.from_wire_dict(body)
        # container arm; body is a JSON list/dict of inner-encoded values
        if target in {"list", "tuple"}:
            if not isinstance(body, list):
                msg = (
                    f"alias {alias_name!r} container constructor {tag!r} "
                    f"payload must be a JSON array; got "
                    f"{type(body).__name__}."
                )
                raise TypeError(msg)
            return tuple(decode_one(item, stored=stored) for item in body)
        # target == "dict"
        if not isinstance(body, dict):
            msg = (
                f"alias {alias_name!r} dict constructor {tag!r} payload "
                f"must be a JSON object; got {type(body).__name__}."
            )
            raise TypeError(msg)
        return {k: decode_one(v, stored=stored) for k, v in body.items()}

    def enc(v: FieldValue) -> Encoded:
        return json.dumps(encode_one(v, set()))

    def dec(s: Encoded) -> FieldValue:
        return decode_one(json.loads(s), stored=True)

    def from_json(v: JsonValue) -> FieldValue:
        return decode_one(v, stored=False)

    return TypeTranslation(
        sort=alias_name,
        encode=enc,
        decode=dec,
        inner_kind="sum",
        from_json=from_json,
        auxiliary_sorts=aux_sorts,
        auxiliary_ops=aux_ops,
    )


# ---------------------------------------------------------------------------
# TaggedUnion as field type (closed sum sort dispatched by discriminator)
# ---------------------------------------------------------------------------

# A ``dx.TaggedUnion`` subclass declared with a ``discriminator=`` keyword is
# a sum over the variants registered against it (``cls.__variants__``). When
# a Model field is annotated with the union root, the field accepts any
# variant; on encode the variant is dumped to its record dict (which already
# carries the discriminator value), on decode the discriminator field
# selects which variant to instantiate. The wire format is therefore the
# variant's natural ``model_dump`` shape; no envelope and no synthesised
# constructor tag is needed because the discriminator IS the constructor
# tag, baked into every variant.
#
# The translation also exposes the closed sum sort plus per-variant
# constructor ops via ``auxiliary_spec``, so the parent Model's Theory
# carries the same panproto-native sum-sort shape as a Model-ref
# recursive alias would. That provider runs when the Theory is built
# rather than when the field is classified, so the sum sort names the
# variants registered by then; a root with none yet contributes an
# empty closed sum, which gains its constructors once the variants are
# imported and the Theory is next built.


def _parse_wire(stored: Encoded) -> JsonValue:
    """Return the wire JSON of a stored tagged-union value.

    A tagged-union translation stores the chosen variant's wire JSON as
    text, and decoding that text yields a variant whose own wire JSON is
    the same, so the JSON form of the decoded value is the text parsed;
    nothing is decoded to a Model.

    Parameters
    ----------
    stored
        The stored text of a tagged-union value.

    Returns
    -------
    JsonValue
        The variant's wire JSON.

    Raises
    ------
    json.JSONDecodeError
        If ``stored`` is not JSON text.
    """
    return cast("JsonValue", json.loads(stored))


def _print_wire(wire: JsonValue) -> Encoded:
    """Return the stored text of a tagged-union value given its wire JSON.

    The inverse of :func:`_parse_wire`: the tagged-union encoders store
    ``json.dumps`` of the variant's wire JSON, so the wire JSON of a
    stored value is printed back the same way, without validating the
    variant a second time.

    Parameters
    ----------
    wire
        The wire JSON of a previously validated variant.

    Returns
    -------
    str
        Its stored text.
    """
    return json.dumps(wire)


def _is_tagged_union_root(cls: type) -> bool:
    """Return True iff ``cls`` is a ``TaggedUnion`` subclass declaring a discriminator.

    Notes
    -----
    Whether any variant is registered yet does not enter the test. The
    registry is written by each variant's own class body, so a root
    declared in a module that must not import its variants (the layered
    case: root low, variants high) has an empty registry for as long as
    nothing has imported them. Gating on the registry would make a
    field's legality depend on import order, which is exactly the
    coupling the encode, decode and Theory paths avoid by reading
    ``cls.__variants__`` live.
    """
    from didactic.fields._unions import TaggedUnion  # noqa: PLC0415

    if not issubclass(cls, TaggedUnion):
        return False
    if cls is TaggedUnion:
        return False
    return cls.__discriminator__ is not None


def _tagged_union_translation(cls: type) -> TypeTranslation:
    """Build a TypeTranslation for a ``dx.TaggedUnion`` root used as a field type.

    The encoded form is the JSON dump of the chosen variant (a dict
    that already carries the discriminator field). The decoder
    inspects the discriminator field, looks the variant up in
    ``cls.__variants__``, and instantiates it via ``model_validate``.
    Every lookup reads the registry as it stands at that moment, so a
    variant registered after this call participates like any other.

    A payload missing the discriminator, or naming a value no variant
    claims, raises ``ValueError``; the construction and JSON-loading
    paths turn that into a ``ValidationError`` entry against the field.
    """
    discriminator = cast("str", cls.__discriminator__)  # type: ignore[attr-defined]
    union_name = cls.__name__

    def current_variants() -> dict[object, type[Model]]:
        live = cast(
            "dict[object, type[Model]]",
            cls.__variants__,  # type: ignore[attr-defined]
        )
        return dict(live)

    def encode_one(value: object) -> JsonValue:
        variants_by_value = current_variants()
        # A dict carrying the discriminator is treated as a payload that
        # would dispatch on ``Root.model_validate``; convert it to the
        # matching variant instance before the wire dump. Without this,
        # ``BinOp.model_validate_json`` would hand each nested
        # ``{"kind": "lit", ...}`` dict straight to this encoder.
        if isinstance(value, dict) and discriminator in value:
            payload = cast("dict[str, JsonValue]", value)
            disc_value = cast("object", payload[discriminator])
            variant_cls = variants_by_value.get(disc_value)
            if variant_cls is None:
                # a dict that names the discriminator is a payload, not a
                # stray value; report the tag it failed to match rather
                # than falling through to the "not a registered variant"
                # message, which would only name its Python type.
                known_values = sorted(repr(v) for v in variants_by_value)
                msg = (
                    f"TaggedUnion {union_name!r} has no variant registered "
                    f"for {discriminator}={disc_value!r}; expected one of "
                    f"[{', '.join(known_values)}]."
                )
                raise ValueError(msg)
            instance = variant_cls.model_validate_json(json.dumps(payload))
            return cast("JsonValue", instance.to_wire_dict())
        for variant_cls in variants_by_value.values():
            if isinstance(value, variant_cls):
                # ``to_wire_dict`` is the JSON object ``model_dump_json``
                # prints, so nested ``tuple[Embed[T], ...]`` /
                # ``dict[str, Embed[T]]`` / nested-Model fields inside the
                # variant get the JSON-safe walk that ``model_dump`` alone
                # skips, read from storage without decoding them.
                return cast("JsonValue", value.to_wire_dict())
        variant_names = sorted(
            cast("type", v).__name__ for v in variants_by_value.values()
        )
        value_type_name = type(cast("object", value)).__name__
        msg = (
            f"value of type {value_type_name} is not a registered variant "
            f"of TaggedUnion {union_name!r}; expected one of {variant_names}."
        )
        raise TypeError(msg)

    def select_variant(payload: JsonValue) -> tuple[type[Model], JsonObject]:
        variants_by_value = current_variants()
        if not isinstance(payload, dict):
            msg = (
                f"TaggedUnion {union_name!r} payload must be a dict; got "
                f"{type(payload).__name__}."
            )
            raise TypeError(msg)
        if discriminator not in payload:
            msg = (
                f"TaggedUnion {union_name!r} payload is missing discriminator "
                f"field {discriminator!r}; got keys {sorted(payload)!r}."
            )
            raise ValueError(msg)
        disc_value = payload[discriminator]
        variant_cls = variants_by_value.get(disc_value)
        if variant_cls is None:
            known_values = sorted(repr(v) for v in variants_by_value)
            msg = (
                f"TaggedUnion {union_name!r} has no variant registered for "
                f"{discriminator}={disc_value!r}; expected one of "
                f"[{', '.join(known_values)}]."
            )
            raise ValueError(msg)
        return variant_cls, payload

    def enc(v: FieldValue) -> Encoded:
        return json.dumps(encode_one(v))

    def dec(s: Encoded) -> FieldValue:
        # the stored text is the wire JSON of a variant validated when it
        # was encoded; rebuild it without validating its subtree again.
        variant_cls, payload = select_variant(json.loads(s))
        return variant_cls.from_wire_dict(payload)

    def from_json(v: JsonValue) -> FieldValue:
        # Route through ``model_validate_json`` so the variant's per-field
        # ``from_json`` callables get a chance to coerce JSON-shaped values
        # (e.g. list -> tuple for ``tuple[float, ...]`` fields) before
        # construction. ``model_validate`` would feed the raw JSON shape
        # straight to the field encoders, which expect Python-native types.
        variant_cls, payload = select_variant(v)
        return variant_cls.model_validate_json(json.dumps(payload))

    def aux_spec() -> tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]:
        return _tagged_union_aux_spec(union_name, discriminator, current_variants())

    return TypeTranslation(
        sort=union_name,
        encode=enc,
        decode=dec,
        inner_kind="sum",
        from_json=from_json,
        auxiliary_spec=aux_spec,
        to_wire=_parse_wire,
        from_wire=_print_wire,
    )


def _tagged_union_aux_spec(
    union_name: str,
    discriminator: str,
    variants_by_value: dict[object, type[Model]],
) -> tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]:
    """Build the auxiliary sort/op records for a TaggedUnion used as a field type.

    Constructor names are ``<UnionName>_<discriminator-value>`` (the
    discriminator value is the natural variant identifier and matches
    what the wire format already carries). Each constructor op takes
    the variant's primary sort as its single input and outputs the
    union sort. The closed sum sort declares ``Closed`` against every
    constructor name.

    Called once per Theory build rather than once per classify, so
    ``variants_by_value`` is whatever the root's registry holds by then.
    An empty registry gives a closed sum over no constructors.
    """
    constructor_table: dict[str, type[Model]] = {}
    for disc_value, variant_cls in variants_by_value.items():
        tag = f"{union_name}_{disc_value!s}"
        constructor_table[tag] = variant_cls
    constructor_names: list[JsonValue] = list(constructor_table)
    sorts: list[SpecRecord] = [_sum_sort_record(union_name, constructor_names)]
    ops: list[SpecRecord] = [
        {
            "name": tag,
            "inputs": [["v", variant_cls.__name__, "No"]],
            "output": union_name,
        }
        for tag, variant_cls in constructor_table.items()
    ]
    # Reference the discriminator name in a metadata field on the sum
    # sort so consumers can introspect the dispatch convention without
    # round-tripping the Python class. The panproto schema spec ignores
    # unknown keys; this is purely informational.
    sorts[0]["discriminator"] = discriminator
    return tuple(sorts), tuple(ops)


def _classify_tagged_union_union(roots: tuple[type, ...]) -> TypeTranslation:
    """Classify ``A | B | ...`` where every arm is a ``TaggedUnion`` root.

    Dispatches at runtime via the union of the roots' variant
    registries. Requires every root to share the same discriminator
    field name (otherwise the wire format would not unambiguously
    identify a variant) and requires the discriminator-value sets to
    be disjoint across roots (otherwise dispatch is ambiguous).
    Both checks happen at classify time; failure raises
    ``TypeNotSupportedError`` with a message naming the offending
    spelling.

    The auxiliary Theory shape (``aux_sorts`` / ``aux_ops``) names the
    union as ``<RootA>__or__<RootB>`` and contributes one constructor
    op per variant from every root, mirroring the single-root
    translation.
    """
    discriminators = {
        cast("str | None", getattr(root, "__discriminator__", None)) for root in roots
    }
    if len(discriminators) != 1 or None in discriminators:
        names = sorted(r.__name__ for r in roots)
        msg = (
            "Union of TaggedUnion roots requires every arm to share the same "
            f"discriminator field name; got roots {names!r} with "
            f"discriminators {sorted(filter(None, discriminators))!r}."
        )
        raise TypeNotSupportedError(msg)
    discriminator = cast("str", next(iter(discriminators)))
    union_name = "__or__".join(r.__name__ for r in roots)

    def current_variants() -> dict[object, type[Model]]:
        """Snapshot the merged variant table; last-writer-wins on collisions.

        Overlap detection is deferred to the encode/decode paths via
        ``_check_overlap_for(value)`` so a model whose union-typed field
        is *never* encoded with a colliding variant remains usable. The
        failure message at encode time names both colliding classes.
        """
        merged: dict[object, type[Model]] = {}
        for root in roots:
            live = cast(
                "dict[object, type[Model]]",
                root.__variants__,  # type: ignore[attr-defined]
            )
            merged.update(live)
        return merged

    def _check_overlap_for(value: object) -> None:
        owners: list[type[Model]] = []
        for root in roots:
            live = cast(
                "dict[object, type[Model]]",
                root.__variants__,  # type: ignore[attr-defined]
            )
            owner = live.get(value)
            if owner is not None and owner not in owners:
                owners.append(owner)
        if len(owners) > 1:
            root_names = sorted(r.__name__ for r in roots)
            owner_names = sorted(o.__name__ for o in owners)
            msg = (
                f"Union of TaggedUnion roots {root_names!r} has "
                f"overlapping discriminator value {value!r}: registered "
                f"to {owner_names!r}. Discriminator values must be "
                "disjoint across union arms."
            )
            raise TypeError(msg)

    def aux_spec() -> tuple[tuple[SpecRecord, ...], tuple[SpecRecord, ...]]:
        return _tagged_union_aux_spec(union_name, discriminator, current_variants())

    def encode_one(value: object) -> JsonValue:
        variants = current_variants()
        if isinstance(value, dict) and discriminator in value:
            payload = cast("dict[str, JsonValue]", value)
            disc_value = cast("object", payload[discriminator])
            _check_overlap_for(disc_value)
            variant_cls = variants.get(disc_value)
            if variant_cls is None:
                # see the single-root encoder: a dict naming the
                # discriminator is a payload, so name the tag it missed.
                known_values = sorted(repr(v) for v in variants)
                msg = (
                    f"{union_name!r} has no variant registered for "
                    f"{discriminator}={disc_value!r}; expected one of "
                    f"[{', '.join(known_values)}]."
                )
                raise ValueError(msg)
            instance = variant_cls.model_validate_json(json.dumps(payload))
            return cast("JsonValue", instance.to_wire_dict())
        instance_disc = getattr(cast("object", value), discriminator, None)
        if instance_disc is not None:
            _check_overlap_for(instance_disc)
        for variant_cls in variants.values():
            if isinstance(value, variant_cls):
                return cast("JsonValue", value.to_wire_dict())
        variant_names = sorted(cast("type", v).__name__ for v in variants.values())
        value_type_name = type(cast("object", value)).__name__
        msg = (
            f"value of type {value_type_name} is not a registered variant "
            f"of {union_name!r}; expected one of {variant_names}."
        )
        raise TypeError(msg)

    def select_variant(payload: JsonValue) -> tuple[type[Model], JsonObject]:
        variants = current_variants()
        if not isinstance(payload, dict):
            msg = (
                f"{union_name!r} payload must be a dict; got {type(payload).__name__}."
            )
            raise TypeError(msg)
        if discriminator not in payload:
            msg = (
                f"{union_name!r} payload is missing discriminator "
                f"field {discriminator!r}; got keys {sorted(payload)!r}."
            )
            raise ValueError(msg)
        disc_value = payload[discriminator]
        _check_overlap_for(disc_value)
        variant_cls = variants.get(disc_value)
        if variant_cls is None:
            known_values = sorted(repr(v) for v in variants)
            msg = (
                f"{union_name!r} has no variant registered for "
                f"{discriminator}={disc_value!r}; expected one of "
                f"[{', '.join(known_values)}]."
            )
            raise ValueError(msg)
        return variant_cls, payload

    def enc(v: FieldValue) -> Encoded:
        return json.dumps(encode_one(v))

    def dec(s: Encoded) -> FieldValue:
        # see the single-root decoder: stored text is rebuilt, not revalidated.
        variant_cls, payload = select_variant(json.loads(s))
        return variant_cls.from_wire_dict(payload)

    def from_json(v: JsonValue) -> FieldValue:
        variant_cls, payload = select_variant(v)
        return variant_cls.model_validate_json(json.dumps(payload))

    return TypeTranslation(
        sort=union_name,
        encode=enc,
        decode=dec,
        inner_kind="sum",
        from_json=from_json,
        auxiliary_spec=aux_spec,
        to_wire=_parse_wire,
        from_wire=_print_wire,
    )


# ---------------------------------------------------------------------------
# Annotated handling
# ---------------------------------------------------------------------------


def _expand_type_alias(typ: TypeForm) -> TypeForm:
    """Substitute concrete arguments through a PEP 695 type alias.

    Three shapes are recognised:

    1. ``Foo[X, Y]`` where ``Foo`` is a ``TypeAliasType`` such as
       ``type Foo[T, U] = Annotated[T, ..., U]``. Returns the alias's
       ``__value__`` with each ``TypeVar`` replaced by the matching
       argument. The didactic ``Embed`` and ``Ref`` aliases are the
       only in-tree producers of this shape.
    2. A bare non-recursive ``TypeAliasType`` such as
       ``type Kind = Literal["a","b"]``. Returns the alias's
       ``__value__`` directly.
    3. A recursive JSON-shaped ``TypeAliasType`` such as the canonical
       ``JsonValue``. Returns the alias *unchanged* so that ``classify``
       can build a ``_json_alias_translation`` for it. (Unwrapping a
       recursive alias would loop on the self-reference.)

    Substitution walks one level of ``Annotated[...]`` and replaces type
    variables that appear either as the base type or anywhere in the
    metadata tuple. Other type-alias shapes are out of scope.
    """
    # bare alias: ``type Kind = Literal[...]``. ``TypeAliasType`` falls
    # outside the static ``TypeForm`` union (which only covers nominal
    # ``type`` and ``UnionType``), so the isinstance check needs an
    # ``object`` view of ``typ``.
    if isinstance(cast("object", typ), TypeAliasType):
        alias = cast("TypeAliasType", typ)
        # recursive alias: leave unwrapped so classify can build the
        # appropriate fixpoint translation. Two recursive shapes are
        # accepted: pure JSON-shaped (handled by ``_json_alias_translation``)
        # and the wider Model-ref shape (``_alias_sum_translation``).
        # Anything else is rejected up front with a clear message.
        if _has_self_reference(alias.__value__, alias.__name__, id(alias)):
            model_arms_probe: list[type] = []
            if not _arm_is_model_or_json_shape(
                alias.__value__,
                alias.__name__,
                id(alias),
                0,
                model_arms_probe,
            ):
                msg = (
                    f"recursive type alias {alias.__name__!r} contains an arm "
                    "that is not in the supported allow-list (primitive "
                    "scalars, dx.Model subclasses, list[X], tuple[X, ...], "
                    "dict[str, X], unions of these, and self-references). "
                    "Restrict the alias to the supported subset, or use a "
                    "dx.TaggedUnion."
                )
                raise TypeNotSupportedError(msg)
            return cast("TypeForm", alias)
        return cast("TypeForm", alias.__value__)
    # parameterised alias: ``Foo[X, Y]``
    origin = get_origin(typ)
    if not isinstance(origin, TypeAliasType):
        return typ
    params = origin.__type_params__
    args = get_args(typ)
    if len(params) != len(args):
        return typ
    substitution: dict[Opaque, Opaque] = dict(zip(params, args, strict=True))
    value = origin.__value__
    if get_origin(value) is Annotated:
        value_args = get_args(value)
        new_base = substitution.get(value_args[0], value_args[0])
        new_meta = tuple(substitution.get(m, m) for m in value_args[1:])
        return cast("TypeForm", Annotated[new_base, *new_meta])
    return cast("TypeForm", substitution.get(value, value))


# Public re-export under a non-underscored name, intended for tests and
# tooling that need to introspect a PEP 695 alias substitution. The
# underscored ``_expand_type_alias`` name is retained for backwards
# compatibility within this module.
expand_type_alias = _expand_type_alias


def unwrap_annotated(typ: TypeForm) -> tuple[TypeForm, tuple[Opaque, ...]]:
    """Split ``Annotated[T, x, y, z]`` into ``(T, (x, y, z))``.

    Parameters
    ----------
    typ
        The (possibly Annotated-wrapped) type. PEP 695 type aliases
        whose value is ``Annotated[...]`` are expanded first so callers
        can treat them uniformly.

    Returns
    -------
    tuple
        ``(base_type, metadata)``. If ``typ`` was not Annotated, metadata
        is an empty tuple and ``base_type`` is ``typ``.
    """
    expanded = _expand_type_alias(typ)
    if get_origin(expanded) is Annotated:
        args = get_args(expanded)
        return args[0], tuple(args[1:])
    return expanded, ()


# ---------------------------------------------------------------------------
# Container handling
# ---------------------------------------------------------------------------


def _at_element[V, R](key: str | int, convert: Callable[[V], R], value: V) -> R:
    """Convert one container element, locating nested failures at its key.

    A container of Models or tagged unions validates each element by
    constructing the inner instance. When that construction raises a
    ``ValidationError``, every entry is re-raised with ``loc`` prefixed by
    the element's dict key or list index, so the enclosing model reports
    ``("datasets", "train", "corruption")`` rather than losing the key.

    Parameters
    ----------
    key
        The dict key or list index of the element.
    convert
        The element translation's ``encode`` or ``from_json`` callable.
    value
        The element to convert.

    Returns
    -------
    R
        The converted element.

    Raises
    ------
    didactic.ValidationError
        The element's failures, each located under ``key``.
    """
    from didactic.fields._validators import (  # noqa: PLC0415
        ValidationError,
        ValidationErrorEntry,
    )

    try:
        return convert(value)
    except ValidationError as nested:
        raise ValidationError(
            entries=tuple(
                ValidationErrorEntry(
                    loc=(key, *entry.loc),
                    type=entry.type,
                    msg=entry.msg,
                    axiom=entry.axiom,
                    vertex_id=entry.vertex_id,
                )
                for entry in nested.entries
            ),
            model=nested.model,
        ) from None


def _with_nested(
    translation: TypeTranslation, nested: NestedForm | None
) -> TypeTranslation:
    """Make a container's or a Model's translation store nodes.

    Parameters
    ----------
    translation
        The translation of the type.
    nested
        The type's nested form, or ``None`` if it holds no Models.

    Returns
    -------
    TypeTranslation
        ``translation`` with ``nested`` set and, where it is not ``None``,
        with the text of a value printed from and read into its node.
    """
    if nested is None:
        return replace(translation, nested=None)
    return replace(
        translation,
        nested=nested,
        encode=nested.encode_text,
        decode=nested.decode_text,
        from_wire=nested.wire_text,
    )


def _classify_tuple(
    args: tuple[TypeForm | EllipsisType, ...],
) -> TypeTranslation:
    # tuple[T, ...] -> List T
    if len(args) == 2 and args[1] is Ellipsis:
        head = args[0]
        assert not isinstance(head, EllipsisType)
        inner = classify(head)

        def from_json(value: JsonValue) -> FieldValue:
            if not isinstance(value, list):
                msg = f"expected JSON list, got {type(value).__name__}"
                raise TypeError(msg)
            return tuple(
                _at_element(i, inner.from_json, item) for i, item in enumerate(value)
            )

        # see the optional wrapper: the container carries the element
        # translation's auxiliary contribution through.
        translation = replace(
            inner,
            sort=f"List {_paren(inner.sort)}",
            encode=_make_list_encoder(inner.encode),
            decode=_make_list_decoder(inner.decode),
            is_optional=False,
            inner_kind="list",
            from_json=from_json,
            to_wire=(
                None if inner.to_wire is None else _make_list_to_wire(inner.to_wire)
            ),
            from_wire=None if inner.from_wire is None else _make_list_from_wire(inner),
        )
        return _with_nested(
            translation, None if inner.nested is None else _list_form(inner.nested)
        )
    # heterogeneous tuple; defer until we have product-sort support
    msg = (
        "Heterogeneous tuples (e.g. tuple[A, B, C]) are not yet supported; "
        "use a nested dx.Model or a tuple[T, ...] for now."
    )
    raise TypeNotSupportedError(msg)


def _list_form(inner: NestedForm) -> NestedForm:
    """Return the nested form of ``tuple[T, ...]`` given that of ``T``.

    Parameters
    ----------
    inner
        The element type's nested form.

    Returns
    -------
    NestedForm
        The form whose nodes are lists of the element's nodes.
    """

    def show(node: Node, model_text: Callable[[ModelStorage], str]) -> Encoded:
        return json.dumps([inner.show(x, model_text) for x in cast("list[Node]", node)])

    return NestedForm(
        encode=_make_list_items(inner.encode),
        decode=lambda node: tuple([inner.decode(x) for x in cast("list[Node]", node)]),
        read=lambda v: [inner.read(x) for x in as_list(v)],
        from_wire=lambda v: [inner.from_wire(x) for x in as_list(v)],
        show=show,
    )


def _make_list_encoder(
    inner_encode: Callable[[FieldValue], Encoded],
) -> Callable[[FieldValue], Encoded]:
    # the panproto string is a JSON array literal of the encoded items
    items = _make_list_items(inner_encode)
    return lambda v: json.dumps(items(v))


def _make_list_items[R](
    convert: Callable[[FieldValue], R],
) -> Callable[[FieldValue], list[R]]:
    """Build the element-wise conversion of a ``tuple[T, ...]`` value.

    Parameters
    ----------
    convert
        Validates one element and returns its stored form.

    Returns
    -------
    Callable
        Maps a tuple or list to the stored forms of its elements, and raises
        ``TypeError`` for any other value.
    """

    def items(v: FieldValue) -> list[R]:
        # Accept list as well as tuple so call sites migrating from
        # Pydantic (which transparently coerces list to tuple for
        # tuple-typed fields) do not have to rewrite every
        # ``indices=[0, 1, 2]`` literal. Reject anything else with
        # ``TypeError`` so the caller's ``ValidationError`` carries the
        # field name instead of a bare ``AssertionError``.
        if not isinstance(v, (tuple, list)):
            msg = (
                f"expected tuple or list for tuple[T, ...] field, "
                f"got {type(v).__name__}"
            )
            raise TypeError(msg)
        return [_at_element(i, convert, item) for i, item in enumerate(v)]

    return items


def _make_list_decoder(
    inner_decode: Callable[[Encoded], FieldValue],
) -> Callable[[Encoded], tuple[FieldValue, ...]]:
    def dec(s: Encoded) -> tuple[FieldValue, ...]:
        items: JsonValue = json.loads(s)
        if not isinstance(items, list):
            msg = f"expected JSON list, got {type(items).__name__}"
            raise TypeError(msg)
        return tuple(inner_decode(x) for x in cast("list[Encoded]", items))

    return dec


def _make_list_to_wire(
    inner_to_wire: Callable[[Encoded], JsonValue],
) -> Callable[[Encoded], JsonValue]:
    """Build the ``to_wire`` of a ``tuple[T, ...]`` over a union-holding ``T``.

    Parameters
    ----------
    inner_to_wire
        The element translation's ``to_wire``.

    Returns
    -------
    Callable
        Maps the stored JSON array of element texts to the JSON array of
        the elements' wire forms.
    """

    def to_wire(s: Encoded) -> JsonValue:
        items: JsonValue = json.loads(s)
        if not isinstance(items, list):
            msg = f"expected JSON list, got {type(items).__name__}"
            raise TypeError(msg)
        return [inner_to_wire(x) for x in cast("list[Encoded]", items)]

    return to_wire


def _make_list_from_wire(inner: TypeTranslation) -> Callable[[JsonValue], Encoded]:
    """Build the ``from_wire`` of a ``tuple[T, ...]`` over a Model-holding ``T``.

    Parameters
    ----------
    inner
        The element translation.

    Returns
    -------
    Callable
        Maps the wire JSON array of a stored tuple back to the stored JSON
        array of element texts, through the element's ``encode_wire``.
    """

    def from_wire(v: JsonValue) -> Encoded:
        if not isinstance(v, list):
            msg = f"expected JSON list, got {type(v).__name__}"
            raise TypeError(msg)
        return json.dumps([inner.encode_wire(item) for item in v])

    return from_wire


def _classify_frozenset(args: tuple[TypeForm, ...]) -> TypeTranslation:
    if len(args) != 1:
        msg = f"frozenset must have exactly one type parameter; got {args!r}"
        raise TypeNotSupportedError(msg)
    inner = classify(args[0])

    def members(v: FieldValue) -> Iterable[FieldValue]:
        # Accept any non-string iterable that can lawfully be coerced to
        # ``frozenset`` (set, frozenset, list, tuple). The same reasoning
        # as the tuple encoder applies: Pydantic coerces, callers
        # migrating across should not have to rewrite every literal, and
        # rejecting via ``TypeError`` keeps the failure inside
        # ``ValidationError``.
        if isinstance(v, (str, bytes, bytearray)) or not isinstance(
            v, (frozenset, set, list, tuple)
        ):
            msg = (
                f"expected frozenset, set, list, or tuple for frozenset[T] "
                f"field, got {type(v).__name__}"
            )
            raise TypeError(msg)
        return v

    def enc(v: FieldValue) -> Encoded:
        return json.dumps(sorted(inner.encode(item) for item in members(v)))

    def dec(s: Encoded) -> frozenset[FieldValue]:
        items: JsonValue = json.loads(s)
        if not isinstance(items, list):
            msg = f"expected JSON list for frozenset, got {type(items).__name__}"
            raise TypeError(msg)
        return frozenset(inner.decode(x) for x in cast("list[Encoded]", items))

    def from_json(value: JsonValue) -> FieldValue:
        if not isinstance(value, list):
            msg = f"expected JSON list for frozenset, got {type(value).__name__}"
            raise TypeError(msg)
        return frozenset(inner.from_json(item) for item in value)

    def to_wire(s: Encoded) -> JsonValue:
        # ``_to_json_safe`` renders a decoded frozenset sorted by the repr
        # of each element's JSON form. Equal stored texts decode to equal
        # elements, which the frozenset holds once, so repeats are dropped.
        assert inner.to_wire is not None
        items: JsonValue = json.loads(s)
        if not isinstance(items, list):
            msg = f"expected JSON list for frozenset, got {type(items).__name__}"
            raise TypeError(msg)
        unique = dict.fromkeys(cast("list[Encoded]", items))
        return sorted((inner.to_wire(x) for x in unique), key=repr)

    def from_wire(v: JsonValue) -> Encoded:
        if not isinstance(v, list):
            msg = f"expected JSON list for frozenset, got {type(v).__name__}"
            raise TypeError(msg)
        return json.dumps(sorted({inner.encode_wire(item) for item in v}))

    def nested_form(form: NestedForm) -> NestedForm:
        def from_wire(v: JsonValue) -> Node:
            return form.in_order(form.from_wire(x) for x in as_list(v))

        def show(node: Node, model_text: Callable[[ModelStorage], str]) -> Encoded:
            nodes = cast("list[Node]", node)
            return json.dumps([form.show(x, model_text) for x in nodes])

        return NestedForm(
            encode=lambda v: form.in_order(form.encode(x) for x in members(v)),
            decode=lambda node: frozenset(
                [form.decode(x) for x in cast("list[Node]", node)]
            ),
            read=lambda v: form.in_order(form.read(x) for x in as_list(v)),
            from_wire=from_wire,
            show=show,
        )

    translation = replace(
        inner,
        sort=f"Set {_paren(inner.sort)}",
        encode=enc,
        decode=dec,
        is_optional=False,
        inner_kind="set",
        from_json=from_json,
        to_wire=None if inner.to_wire is None else to_wire,
        from_wire=None if inner.from_wire is None else from_wire,
    )
    return _with_nested(
        translation, None if inner.nested is None else nested_form(inner.nested)
    )


def _classify_dict(args: tuple[TypeForm, ...]) -> TypeTranslation:
    if len(args) != 2:
        msg = f"dict must have exactly two type parameters; got {args!r}"
        raise TypeNotSupportedError(msg)
    key_type, value_type = args
    if key_type is not str:
        msg = (
            "didactic dict fields must use str keys; "
            f"got dict[{key_type!r}, ...]. Use a nested dx.Model for keyed records."
        )
        raise TypeNotSupportedError(msg)
    inner = classify(value_type)

    def items[R](v: FieldValue, convert: Callable[[FieldValue], R]) -> dict[str, R]:
        assert isinstance(v, dict)
        return {k: _at_element(k, convert, val) for k, val in v.items()}

    def enc(v: FieldValue) -> Encoded:
        return json.dumps(items(v, inner.encode))

    def dec(s: Encoded) -> dict[str, FieldValue]:
        items: JsonValue = json.loads(s)
        if not isinstance(items, dict):
            msg = f"expected JSON object for dict, got {type(items).__name__}"
            raise TypeError(msg)
        return {
            k: inner.decode(v) for k, v in cast("dict[str, Encoded]", items).items()
        }

    def from_json(value: JsonValue) -> FieldValue:
        if not isinstance(value, dict):
            msg = f"expected JSON object for dict, got {type(value).__name__}"
            raise TypeError(msg)
        return {k: _at_element(k, inner.from_json, v) for k, v in value.items()}

    def to_wire(s: Encoded) -> JsonValue:
        assert inner.to_wire is not None
        items: JsonValue = json.loads(s)
        if not isinstance(items, dict):
            msg = f"expected JSON object for dict, got {type(items).__name__}"
            raise TypeError(msg)
        return {
            k: inner.to_wire(v) for k, v in cast("dict[str, Encoded]", items).items()
        }

    def from_wire(v: JsonValue) -> Encoded:
        if not isinstance(v, dict):
            msg = f"expected JSON object for dict, got {type(v).__name__}"
            raise TypeError(msg)
        return json.dumps({k: inner.encode_wire(val) for k, val in v.items()})

    def nested_form(form: NestedForm) -> NestedForm:
        owner = "dict[str, T]"

        def show(node: Node, model_text: Callable[[ModelStorage], str]) -> Encoded:
            nodes = cast("dict[str, Node]", node)
            return json.dumps({k: form.show(x, model_text) for k, x in nodes.items()})

        return NestedForm(
            encode=lambda v: OrderedDict(items(v, form.encode)),
            decode=lambda node: {
                k: form.decode(x) for k, x in cast("dict[str, Node]", node).items()
            },
            read=lambda v: OrderedDict(
                {k: form.read(x) for k, x in as_object(v, owner).items()}
            ),
            from_wire=lambda v: OrderedDict(
                {k: form.from_wire(x) for k, x in as_object(v, owner).items()}
            ),
            show=show,
        )

    translation = replace(
        inner,
        sort=f"Map String {_paren(inner.sort)}",
        encode=enc,
        decode=dec,
        is_optional=False,
        inner_kind="map",
        from_json=from_json,
        to_wire=None if inner.to_wire is None else to_wire,
        from_wire=None if inner.from_wire is None else from_wire,
    )
    return _with_nested(
        translation, None if inner.nested is None else nested_form(inner.nested)
    )


# ---------------------------------------------------------------------------
# Literal (enum) handling
# ---------------------------------------------------------------------------


def _classify_literal(args: tuple[FieldValue, ...]) -> TypeTranslation:
    if not args:
        msg = "Literal[...] must have at least one value"
        raise TypeNotSupportedError(msg)
    # require all args to share a single concrete type
    types = {type(a) for a in args}
    if len(types) != 1:
        msg = (
            f"Literal members must all share one type; got {types!r}. "
            "Use a discriminated dx.TaggedUnion for heterogeneous enums."
        )
        raise TypeNotSupportedError(msg)
    inner_type = next(iter(types))
    if inner_type not in _SCALARS:
        msg = f"Literal of {inner_type.__name__} is not a supported sort"
        raise TypeNotSupportedError(msg)
    inner = _scalar_translation(inner_type)
    members = ", ".join(repr(a) for a in args)

    allowed: frozenset[FieldValue] = frozenset(args)

    def enc(v: FieldValue) -> Encoded:
        if v not in allowed:
            msg = f"value {v!r} is not in Literal[{members}]"
            raise ValueError(msg)
        return inner.encode(v)

    def dec(s: Encoded) -> FieldValue:
        v = inner.decode(s)
        if v not in allowed:
            msg = f"decoded value {v!r} is not in Literal[{members}]"
            raise ValueError(msg)
        return v

    def from_json(v: JsonValue) -> FieldValue:
        decoded = inner.from_json(v)
        if decoded not in allowed:
            msg = f"value {decoded!r} is not in Literal[{members}]"
            raise ValueError(msg)
        return decoded

    return TypeTranslation(
        sort=f"Enum {{{members}}}",
        encode=enc,
        decode=dec,
        inner_kind="enum",
        from_json=from_json,
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


_NONE_TEXT = "null"
"""The wire text of ``None`` in a ``T | None`` field."""

_NONE_TEXT_FAMILY = re.compile(r"^null\\*$")
"""``"null"`` followed by any run of backslashes: the encodings that must
be escaped so that a present value can never be read back as ``None``."""


def _escape_none_text(encoded: Encoded) -> Encoded:
    r"""Keep a present value's wire text distinct from ``None``'s.

    A present value encodes as itself unless that text is ``"null"``
    followed by zero or more backslashes, in which case one backslash is
    appended. So ``"null"`` becomes ``"null\\"``, ``"null\\"`` becomes
    ``"null\\\\"``, and every other text is unchanged. Together with
    :func:`_unescape_none_text` this is a bijection between all texts and
    all texts other than ``"null"``, which leaves ``"null"`` free to mean
    ``None`` for any inner encoder. Nothing but that family changes its
    wire form, so stored and pickled values round-trip as before.
    """
    return encoded + "\\" if _NONE_TEXT_FAMILY.match(encoded) else encoded


def _unescape_none_text(encoded: Encoded) -> Encoded:
    """Undo :func:`_escape_none_text` for a text that is not ``"null"``."""
    if encoded != _NONE_TEXT and _NONE_TEXT_FAMILY.match(encoded):
        return encoded[:-1]
    return encoded


def classify(typ: TypeForm) -> TypeTranslation:
    """Classify a Python type hint and return a TypeTranslation.

    Parameters
    ----------
    typ
        The annotation to classify. Must be already resolved (no
        ForwardRef objects, no string annotations).

    Returns
    -------
    TypeTranslation
        The sort name, encoder, decoder, and classification metadata.

    Raises
    ------
    TypeNotSupportedError
        If the annotation is not (yet) representable as a panproto sort.

    See Also
    --------
    unwrap_annotated : split Annotated metadata before calling classify.
    """
    # Expand PEP 695 type aliases (``Embed[T]``, ``Ref[T]``) so the
    # downstream Annotated logic sees the underlying form. Recursive
    # aliases come back unwrapped; we dispatch on shape (Model-ref
    # gets the closed sum-sort translation; pure JSON-shaped gets the
    # opaque JSON-fixpoint translation).
    typ = _expand_type_alias(typ)
    if isinstance(cast("object", typ), TypeAliasType):
        alias = cast("TypeAliasType", typ)
        # ``_expand_type_alias`` only returns a ``TypeAliasType`` when
        # the alias passed the wider Model-or-JSON allow-list. Now
        # decide which translation to build: any Model arm forces the
        # sum-sort path; pure JSON-shaped uses the opaque fixpoint.
        sig = _collect_alias_signature(alias)
        if sig.model_arms:
            return _alias_sum_translation(alias)
        return _json_alias_translation(alias.__name__)
    # Annotated[T, ...]; strip metadata, recurse on the base
    if get_origin(typ) is Annotated:
        base, metadata = unwrap_annotated(typ)
        # ``Ref[Foo]`` injects a Ref sentinel; classify as a string-id edge
        if _has_ref_marker(metadata):
            return _ref_translation(metadata)
        # ``Embed[Foo]`` injects an Embed sentinel; classify as an owned sub-vertex
        if _has_embed_marker(metadata):
            return _embed_translation(base, metadata)
        inner = classify(base)
        # the rest of the metadata is consumed elsewhere (in _fields.FieldSpec)
        return TypeTranslation(
            sort=inner.sort,
            encode=inner.encode,
            decode=inner.decode,
            is_optional=inner.is_optional,
            inner_kind=(
                inner.inner_kind if inner.inner_kind != "scalar" else "refinement"
            ),
            from_json=inner.from_json,
            to_wire=inner.to_wire,
            from_wire=inner.from_wire,
            nested=inner.nested,
        )

    # Symbolic GADT terms are a first-class wire value. They encode as the
    # same tagged JSON AST passed to Panproto, which makes an arbitrary index
    # round-trip without reducing it to a display string.
    from didactic.gadt._ast import Term  # noqa: PLC0415

    if typ is Term:
        return _gadt_term_translation()

    # T | None; unwrap a single Optional layer
    inner_type, was_optional = _strip_optional(typ)
    if was_optional:
        inner = classify(inner_type)

        def enc(v: FieldValue) -> Encoded:
            return _NONE_TEXT if v is None else _escape_none_text(inner.encode(v))

        def dec(s: Encoded) -> FieldValue:
            return None if s == _NONE_TEXT else inner.decode(_unescape_none_text(s))

        def from_json(v: JsonValue) -> FieldValue:
            return None if v is None else inner.from_json(v)

        def to_wire(s: Encoded) -> JsonValue:
            assert inner.to_wire is not None
            return None if s == _NONE_TEXT else inner.to_wire(_unescape_none_text(s))

        def from_wire(v: JsonValue) -> Encoded:
            return _NONE_TEXT if v is None else _escape_none_text(inner.encode_wire(v))

        def nested_form(form: NestedForm) -> NestedForm:
            # the text of a present value starts a JSON object or array, so
            # it never needs the escape that keeps it apart from None's
            return NestedForm(
                encode=lambda v: None if v is None else form.encode(v),
                decode=lambda node: None if node is None else form.decode(node),
                read=lambda v: None if v is None or v == _NONE_TEXT else form.read(v),
                from_wire=lambda v: None if v is None else form.from_wire(v),
                show=lambda node, model_text: (
                    _NONE_TEXT if node is None else form.show(node, model_text)
                ),
            )

        # ``replace`` carries the inner translation's auxiliary
        # contribution through: wrapping a value in ``T | None`` changes
        # how it is spelled on the wire, not which sorts the parent
        # Model's Theory has to declare.
        translation = replace(
            inner,
            sort=f"Maybe {_paren(inner.sort)}",
            encode=enc,
            decode=dec,
            is_optional=True,
            inner_kind=inner.inner_kind,
            from_json=from_json,
            to_wire=None if inner.to_wire is None else to_wire,
            from_wire=None if inner.from_wire is None else from_wire,
        )
        return _with_nested(
            translation, None if inner.nested is None else nested_form(inner.nested)
        )

    # scalar
    if isinstance(inner_type, type) and _is_scalar(inner_type):
        return _scalar_translation(inner_type)

    # TaggedUnion root used as a field type: dispatch via the variants'
    # discriminator field. The translation contributes a closed sum
    # sort plus per-variant constructor ops to the parent Model's Theory.
    if isinstance(inner_type, type) and _is_tagged_union_root(inner_type):
        return _tagged_union_translation(inner_type)

    # Bare ``dx.Model`` subclass used as a field type (``items:
    # tuple[Operation, ...]``, ``inner: Operation``). Treat the
    # annotation as if it had been written ``Embed[T]`` -- the wire
    # contract and runtime semantics are identical, and forcing
    # callers to spell out ``Embed`` for every nested record produces
    # boilerplate without information gain. Models that are
    # ``TaggedUnion`` roots have already been routed to the discriminated
    # path above.
    if isinstance(inner_type, type) and _is_bare_model_field_target(inner_type):
        return _bare_model_translation(inner_type)

    # parameterised generics
    origin = get_origin(inner_type)
    args = get_args(inner_type)

    # union of primitive scalars (e.g. ``int | str``) or of TaggedUnion
    # roots (e.g. ``A | B`` where both are TaggedUnion roots); raw unions
    # of non-primitives still raise via ``_classify_primitive_union``
    # below.
    if origin in {Union, UnionType}:
        if all(_is_tagged_union_root(arm) for arm in args if isinstance(arm, type)):
            tagged_arms = [arm for arm in args if isinstance(arm, type)]
            if len(tagged_arms) == len(args) and len(tagged_arms) >= 2:
                return _classify_tagged_union_union(tuple(tagged_arms))
        return _classify_primitive_union(args)

    if origin is tuple:
        return _classify_tuple(args)
    if origin is frozenset:
        return _classify_frozenset(args)
    if origin is dict:
        return _classify_dict(args)
    if origin is Literal:
        return _classify_literal(args)

    # mutable containers; explicitly rejected
    is_mutable_origin = origin in {list, set}
    is_mutable_type = inner_type in {list, set, dict}
    if is_mutable_origin or is_mutable_type:
        msg = (
            f"Mutable container types ({origin or inner_type}) are not "
            "first-class didactic field types. Use tuple[T, ...], frozenset[T], "
            "or dict[str, V]."
        )
        raise TypeNotSupportedError(msg)

    msg = f"Type {typ!r} is not (yet) translatable to a panproto sort."
    raise TypeNotSupportedError(msg)


def _gadt_term_translation() -> TypeTranslation:
    """Build the lossless JSON translation for :class:`didactic.gadt.Term`."""
    from didactic.gadt._ast import Term, term_from_spec  # noqa: PLC0415

    def encode(value: FieldValue) -> Encoded:
        if not isinstance(value, Term):
            msg = f"expected a GADT Term, got {type(value).__name__}"
            raise TypeError(msg)
        return json.dumps(value.to_spec(), sort_keys=True, separators=(",", ":"))

    def decode(value: Encoded) -> FieldValue:
        payload = cast("JsonValue", json.loads(value))
        return term_from_spec(payload)

    def from_json(value: JsonValue) -> FieldValue:
        return term_from_spec(value)

    return TypeTranslation(
        sort="GATTerm",
        encode=encode,
        decode=decode,
        inner_kind="gadt_term",
        from_json=from_json,
    )


def _paren(sort: str) -> str:
    """Wrap a multi-word sort name in parentheses where needed."""
    return f"({sort})" if " " in sort else sort


# ---------------------------------------------------------------------------
# Ref / Embed handling
# ---------------------------------------------------------------------------


def _has_ref_marker(metadata: tuple[Opaque, ...]) -> bool:
    """Whether the metadata tuple includes the Ref sentinel.

    Imported lazily to avoid a cycle: ``_refs`` does not depend on ``_types``,
    but ``_types`` needs to know about the sentinel for classification.
    """
    from didactic.fields._refs import RefSentinel  # noqa: PLC0415

    return any(isinstance(m, RefSentinel) for m in metadata)


def _ref_translation(metadata: tuple[Opaque, ...]) -> TypeTranslation:
    """Build a TypeTranslation for a ``Ref[T]`` field.

    Stored as the target's primary id (a ``str``). The target's name is
    captured in the sort string so the theory builder can emit an edge.

    The Ref alias expands to ``Annotated[str, REF_MARKER, T]``; this
    function recovers ``T`` from the metadata as the first non-sentinel
    entry that names a class or forward-ref string.
    """
    from didactic.fields._refs import RefSentinel  # noqa: PLC0415

    target: Opaque = None
    for m in metadata:
        if isinstance(m, RefSentinel):
            continue
        if isinstance(m, (type, str)):
            target = m
            break
    if target is None:
        msg = "Ref[T] metadata is missing the target type slot"
        raise TypeNotSupportedError(msg)
    target_name: str
    if isinstance(target, type):
        target_name = target.__name__
    else:
        # narrowed to str by the search loop above
        assert isinstance(target, str)
        target_name = target

    def encode(v: FieldValue) -> Encoded:
        # accept either a string id or a Model with an `id` attribute
        if isinstance(v, str):
            return v
        target_id = getattr(v, "id", None)
        if isinstance(target_id, str):
            return target_id
        msg = (
            f"Ref[{target_name}] expected a string id or a Model with "
            f"`.id: str`; got {type(v).__name__}"
        )
        raise TypeError(msg)

    def _ref_decode(s: Encoded) -> FieldValue:
        return s

    def _ref_from_json(v: JsonValue) -> FieldValue:
        # a Ref's wire form is the target's id, always a string
        assert isinstance(v, str)
        return v

    return TypeTranslation(
        sort=f"Ref {target_name}",
        encode=encode,
        decode=_ref_decode,
        inner_kind="ref",
        from_json=_ref_from_json,
    )


def _has_embed_marker(metadata: tuple[Opaque, ...]) -> bool:
    """Whether the metadata tuple includes the Embed sentinel."""
    from didactic.fields._refs import EmbedSentinel  # noqa: PLC0415

    return any(isinstance(m, EmbedSentinel) for m in metadata)


def _is_bare_model_field_target(cls: type) -> bool:
    """Tell whether ``cls`` is a bare ``dx.Model`` usable as ``Embed[cls]``.

    Returns False for ``Model`` itself, for ``TaggedUnion`` (the union
    base class), and for any subclass that is also a ``TaggedUnion``
    root or one of its variants -- those have their own field-type
    classification path. Unparameterised generic Models are also
    excluded since their fields can't round-trip until parameterised.
    """
    from didactic.fields._unions import TaggedUnion  # noqa: PLC0415
    from didactic.models._model import Model  # noqa: PLC0415

    if cls is Model or cls is TaggedUnion:
        return False
    if not issubclass(cls, Model):
        return False
    # Variants and roots both go through the discriminated path: variants
    # because they're handled inside the root's translation, roots because
    # the bare-Model path would lose the dispatch shape.
    return not issubclass(cls, TaggedUnion)


def _bare_model_translation(target_cls: type) -> TypeTranslation:
    """Build the Embed-shaped translation for a bare ``dx.Model`` field type.

    Synthesises the same ``TypeTranslation`` that
    ``_embed_translation(target_cls, (EmbedSentinel(),))`` would build,
    without the caller having to spell ``Embed[T]``. The wire format
    and runtime semantics are identical to the explicit-Embed path.
    """
    from didactic.fields._refs import EmbedSentinel  # noqa: PLC0415

    return _embed_translation(target_cls, (EmbedSentinel(),))


def make_opaque_translation() -> TypeTranslation:
    """Build the translation used for ``dx.field(opaque=True)`` fields.

    The encode/decode pair is never actually invoked: ``Model.__init__``
    short-circuits opaque fields and stores the raw value in a
    per-instance side table (``_opaque_storage``); ``__getattr__``
    pulls from that table without going through the encoded
    ``_storage``. The translation exists only so the rest of the
    machinery (FieldSpec, Theory build, codegen tooling) has something
    to pattern-match without a special-case ``None`` check.

    The wire-format functions return defensive sentinels so any caller
    that *does* route an opaque field through them (e.g. a stale
    ``model_validate_json`` payload) sees a clear error rather than a
    silently-corrupted value.
    """

    def enc(_: FieldValue) -> Encoded:
        msg = "opaque fields do not round-trip through the encoder"
        raise TypeError(msg)

    def dec(_: Encoded) -> FieldValue:
        msg = "opaque fields do not round-trip through the decoder"
        raise TypeError(msg)

    def from_json(_: JsonValue) -> FieldValue:
        msg = "opaque fields do not round-trip from JSON"
        raise TypeError(msg)

    return TypeTranslation(
        sort="Opaque",
        encode=enc,
        decode=dec,
        inner_kind="opaque",
        from_json=from_json,
    )


def _embed_translation(base: TypeForm, metadata: tuple[Opaque, ...]) -> TypeTranslation:
    """Build a TypeTranslation for an ``Embed[T]`` field.

    Stored as the storage of the embedded Model, which the two Models share.
    Decoded by building a ``T`` over that storage (no validation re-runs
    because the storage is already in encoded form). The stored text is a
    JSON object of the embedded Model's fields, in which a field that holds
    Models itself is JSON rather than text (see
    [didactic.types._nested][]).

    When ``T`` is a [didactic.api.TaggedUnion][didactic.api.TaggedUnion] root,
    the encoder preserves the variant subclass identity (the input is a
    variant instance with its own field set), and the decoder dispatches
    on the stored discriminator value to reconstruct the same variant
    subclass instead of the bare root. Without this, every variant's
    extra fields would be invisible after a round-trip through Embed.

    Parameters
    ----------
    base
        The expanded base type of the surrounding ``Annotated[T, ...]``
        form; ``T`` itself, recovered from the alias substitution.
    metadata
        The annotation's metadata tuple; only used to assert that the
        Embed sentinel is present (the target is read from ``base``).

    Notes
    -----
    The target ``T`` must be a [didactic.api.Model][didactic.api.Model] subclass.
    String forward references are not supported here yet; Embed targets
    must be resolved by classification time.
    """
    from didactic.fields._refs import EmbedSentinel  # noqa: PLC0415
    from didactic.fields._unions import TaggedUnion  # noqa: PLC0415
    from didactic.models._model import Model  # noqa: PLC0415

    assert any(isinstance(m, EmbedSentinel) for m in metadata)
    if not (isinstance(base, type) and issubclass(base, Model)):
        msg = (
            f"Embed[T] target must be a didactic.Model subclass; got {base!r}. "
            "String forward references are not yet supported for Embed."
        )
        raise TypeNotSupportedError(msg)

    target_cls: type[Model] = base
    target_name = target_cls.__name__
    owner = f"Embed[{target_name}]"
    is_union_root = (
        issubclass(target_cls, TaggedUnion)
        and target_cls is not TaggedUnion
        and getattr(target_cls, "__discriminator__", None) is not None
    )
    discriminator: str | None = (
        cast("str", target_cls.__discriminator__)  # type: ignore[attr-defined]
        if is_union_root
        else None
    )

    def _resolve_variant(disc_value: JsonValue) -> type[Model]:
        """Pick the variant subclass for a stored Embed[Root] payload.

        The discriminator field is a ``Literal[...]`` of string values
        (the only shape ``TaggedUnion`` accepts), and the panproto
        String encoder is the identity, so the stored discriminator
        value is the raw string. Look it up in the live variant registry;
        fall back to ``target_cls`` if the discriminator key is absent (the
        legacy single-class Embed path) or holds an unregistered value (a
        stale storage from a schema older than the current variant
        registry).
        """
        if disc_value is None:
            return target_cls
        variants = cast(
            "dict[object, type[Model]]",
            target_cls.__variants__,  # type: ignore[attr-defined]
        )
        return variants.get(disc_value, target_cls)

    def encode(v: FieldValue) -> Node:
        # accept either a target_cls instance (or, for TaggedUnion roots,
        # any registered variant instance) or a dict. The dict path goes
        # through ``model_validate_json`` (not ``model_validate``) so each
        # per-field ``from_json`` runs and JSON-shape values like
        # ``[1, 2, 3]`` for a ``tuple[int, ...]`` field get the
        # list-to-tuple coercion before the field encoder asserts.
        if isinstance(v, target_cls):
            return v.to_storage()
        if isinstance(v, dict):
            return target_cls.model_validate_json(json.dumps(v)).to_storage()
        msg = (
            f"Embed[{target_name}] expected a {target_name} instance or dict; "
            f"got {type(v).__name__}"
        )
        raise TypeError(msg)

    def decode(node: Node) -> FieldValue:
        storage = cast("ModelStorage", node)
        if discriminator is None:
            return target_cls.from_storage(storage)
        tag = storage.get(discriminator) if discriminator in storage.names() else None
        return _resolve_variant(tag).from_storage(storage)

    def read(v: JsonValue) -> Node:
        items = as_object(v, owner)
        if discriminator is None:
            return target_cls.read_storage(items)
        variant_cls = _resolve_variant(items.get(discriminator))
        if variant_cls is target_cls:
            # the root declares none of the variant's own fields; keep them
            # as they are for a reader that knows the variant
            return NestedStorage(cast("dict[str, Stored]", items), {}, {})
        return variant_cls.read_storage(items)

    def from_wire(v: JsonValue) -> Node:
        # the wire dict of a stored embedded Model (inside a stored
        # tagged-union value, say) was validated when it was stored;
        # rebuild its storage without validating its subtree again.
        items = as_object(v, owner)
        tag = None if discriminator is None else items.get(discriminator)
        return _resolve_variant(tag).from_wire_dict(items).to_storage()

    def show(node: Node, model_text: Callable[[ModelStorage], str]) -> Encoded:
        return model_text(cast("ModelStorage", node))

    def from_json(v: JsonValue) -> FieldValue:
        # the JSON form is the model_dump dict (decoded values), not
        # the storage dict; route through ``model_validate_json`` so
        # the inner Model's per-field ``from_json`` runs (e.g. JSON
        # list -> tuple for nested ``tuple[T, ...]`` fields).
        if isinstance(v, dict):
            return target_cls.model_validate_json(json.dumps(v))
        msg = f"expected JSON object for Embed[{target_name}]; got {type(v).__name__}"
        raise TypeError(msg)

    nested = NestedForm(
        encode=encode, decode=decode, read=read, from_wire=from_wire, show=show
    )
    return TypeTranslation(
        sort=f"Embed {target_name}",
        encode=nested.encode_text,
        decode=nested.decode_text,
        inner_kind="embed",
        from_json=from_json,
        from_wire=nested.wire_text,
        nested=nested,
    )


__all__ = [
    "TypeNotSupportedError",
    "TypeTranslation",
    "classify",
    "unwrap_annotated",
]
