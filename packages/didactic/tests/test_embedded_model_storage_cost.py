"""Embedded Models are stored in space linear in the size of the tree.

A field that holds a plain Model stores it as a JSON object of its fields'
stored values. A Model beneath it is nested as JSON, never as text inside
that text, so nothing is escaped once more per level. For every shape that
can hold a Model (``M | None``, ``tuple[M, ...]``, ``dict[str, M]``,
``frozenset[M]``, their nestings, ``Annotated`` forms, ``Embed`` of a Model
and of a tagged-union root, a tagged union in between):

- the stored text grows by the same amount at every level;
- so does the work of building, reading down, dumping, and pickling a tree,
  counted as the characters of JSON printed and parsed, the storages made,
  and the Models read;
- building constructs exactly the caller's Models, reading and dumping
  construct none, and validating a dump constructs each node once.

The rest pins the observable output to literal values, and checks that text
whose nested Models are themselves text is read to the same value for every
kind of field.
"""

from __future__ import annotations

import enum
import importlib
import json
import pickle
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, cast
from uuid import UUID

import pytest
from annotated_types import Ge, MinLen
from hypothesis import given, settings
from hypothesis import strategies as st

import didactic.api as dx
from didactic.models import _model
from didactic.models._model import Model
from didactic.models._storage import DictStorage

if TYPE_CHECKING:
    from didactic.models._storage import ModelStorage
    from didactic.types._nested import NestedForm, NestedStorage, Node, Stored
    from didactic.types._typing import FieldValue, JsonValue


class Part(dx.TaggedUnion, discriminator="kind"):
    """A root whose variants hold plain Models."""


def _no_trees() -> dict[str, Tree]:
    return {}


def _no_lists() -> dict[str, tuple[Tree, ...]]:
    return {}


class Tree(dx.Model):
    """A Model that holds its own kind in every supported shape."""

    name: str = "n"
    one: Tree | None = None
    many: tuple[Tree, ...] = ()
    table: dict[str, Tree] = dx.field(default_factory=_no_trees)
    bag: frozenset[Tree] = frozenset()
    grid: tuple[tuple[Tree | None, ...], ...] = ()
    lists: dict[str, tuple[Tree, ...]] = dx.field(default_factory=_no_lists)
    noted: Annotated[tuple[Tree, ...], MinLen(0)] = ()
    owned: dx.Embed[Tree] | None = None
    part: dx.Embed[Part] | None = None
    summand: Part | None = None


class Leaf(Part):
    kind: Literal["leaf"] = "leaf"


class Branch(Part):
    tree: Tree
    trees: tuple[Tree, ...] = ()
    kind: Literal["branch"] = "branch"


# -- cost -----------------------------------------------------------------

type Wrap = Callable[[Tree], Tree]
type Head = Callable[[Tree], Tree | None]


def _branch_tree(part: Part | None) -> Tree | None:
    return part.tree if isinstance(part, Branch) else None


# each shape wraps a tree in one level, finds the wrapped tree again, and
# says how many Models a level constructs
SHAPES: dict[str, tuple[Wrap, Head, int]] = {
    "optional": (lambda t: Tree(one=t), lambda t: t.one, 1),
    "tuple": (lambda t: Tree(many=(t,)), lambda t: next(iter(t.many), None), 1),
    "dict": (lambda t: Tree(table={"k": t}), lambda t: t.table.get("k"), 1),
    "frozenset": (
        lambda t: Tree(bag=frozenset({t})),
        lambda t: next(iter(t.bag), None),
        1,
    ),
    "nested": (
        lambda t: Tree(grid=((None, t), ())),
        lambda t: t.grid[0][1] if t.grid else None,
        1,
    ),
    "dict_of_tuples": (
        lambda t: Tree(lists={"k": (t,)}),
        lambda t: t.lists["k"][0] if t.lists else None,
        1,
    ),
    "annotated": (lambda t: Tree(noted=(t,)), lambda t: next(iter(t.noted), None), 1),
    "embed": (lambda t: Tree(owned=t), lambda t: t.owned, 1),
    "embed_root": (
        lambda t: Tree(part=Branch(tree=t)),
        lambda t: _branch_tree(t.part),
        2,
    ),
    "union": (
        lambda t: Tree(summand=Branch(tree=t)),
        lambda t: _branch_tree(t.summand),
        2,
    ),
}


def _build(shape: str, depth: int) -> Tree:
    wrap, _, _ = SHAPES[shape]
    tree = Tree()
    for _ in range(depth):
        tree = wrap(tree)
    return tree


def _stored_length(tree: Tree) -> int:
    return sum(len(text) for text in tree.to_storage_dict().values())


def _nested_json(tree: Tree) -> dict[str, JsonValue]:
    """Return the JSON object a tree is stored as inside another Model."""
    return json.loads(Tree(one=tree).to_storage_dict()["one"])


def _assert_levels_add_the_same_length(shape: str) -> int:
    """Check depths 2, 3 and 4, before a test builds a deep tree of the shape."""
    two, three, four = (_stored_length(_build(shape, depth)) for depth in (2, 3, 4))
    assert four - three == three - two
    return three - two


@pytest.fixture
def inits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """Count ``Model.__init__`` calls; reset by assigning ``inits[0] = 0``."""
    counter = [0]
    original_init = Model.__init__

    def counting_init(self: Model, **kwargs: FieldValue | JsonValue) -> None:
        counter[0] += 1
        original_init(self, **kwargs)

    monkeypatch.setattr(Model, "__init__", counting_init)
    yield counter


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_every_level_adds_the_same_stored_length(shape: str) -> None:
    per_level = _assert_levels_add_the_same_length(shape)
    base = _stored_length(_build(shape, 2))
    for depth in (4, 8, 16, 32):
        expected = base + per_level * (depth - 2)
        assert _stored_length(_build(shape, depth)) == expected


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("depth", [4, 8, 16, 32])
def test_each_model_is_constructed_once(
    inits: list[int], shape: str, depth: int
) -> None:
    _, head, per_level = SHAPES[shape]
    _assert_levels_add_the_same_length(shape)
    inits[0] = 0
    tree = _build(shape, depth)
    assert inits[0] == 1 + per_level * depth
    inits[0] = 0
    node: Tree | None = tree
    visited = 0
    while node is not None:
        visited += 1
        node = head(node)
    assert visited == depth + 1
    wire = tree.model_dump_json()
    tree.model_dump()
    assert inits[0] == 0
    back = Tree.model_validate_json(wire)
    assert inits[0] == 1 + per_level * depth
    assert back == tree
    assert back.to_storage_dict() == tree.to_storage_dict()
    assert back.model_dump_json() == wire


class Work:
    """Counts of the operations whose number or size depends on the tree."""

    def __init__(self) -> None:
        self.characters = 0
        self.storages = 0
        self.models_read = 0

    def taken(self) -> tuple[int, int, int]:
        """Return the counts since the last call."""
        counts = (self.characters, self.storages, self.models_read)
        self.characters = self.storages = self.models_read = 0
        return counts


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> Work:
    """Count JSON characters, storages, and Models built over a storage."""
    counts = Work()
    dumps, loads, decoder = json.dumps, json.loads, json.JSONDecoder()
    nested = importlib.import_module("didactic.types._nested")
    nested_storage: type[NestedStorage] = nested.NestedStorage
    init_nested, init_dict = nested_storage.__init__, DictStorage.__init__
    from_storage = cast(
        "Callable[[type[Model], ModelStorage], Model]",
        vars(Model)["from_storage"].__func__,
    )

    class CountingDecoder(json.JSONDecoder):
        def raw_decode(self, s: str, idx: int = 0) -> tuple[JsonValue, int]:
            counts.characters += len(s)
            return decoder.raw_decode(s, idx)

    def counting_dumps(
        value: JsonValue,
        *,
        indent: int | None = None,
        sort_keys: bool = False,
        ensure_ascii: bool = True,
    ) -> str:
        text = dumps(
            value, indent=indent, sort_keys=sort_keys, ensure_ascii=ensure_ascii
        )
        counts.characters += len(text)
        return text

    def counting_loads(text: str) -> JsonValue:
        counts.characters += len(text)
        return loads(text)

    def counting_repr(value: JsonValue) -> str:
        text = repr(value)
        counts.characters += len(text)
        return text

    def counting_nested(
        self: NestedStorage,
        items: Mapping[str, Stored],
        nodes: dict[str, Node],
        forms: Mapping[str, NestedForm],
    ) -> None:
        counts.storages += 1
        init_nested(self, items, nodes, forms)

    def counting_dict(self: DictStorage, items: Mapping[str, str]) -> None:
        counts.storages += 1
        init_dict(self, items)

    def counting_read(cls: type[Model], storage: ModelStorage) -> Model:
        counts.models_read += 1
        return from_storage(cls, storage)

    monkeypatch.setattr(json, "dumps", counting_dumps)
    monkeypatch.setattr(json, "loads", counting_loads)
    monkeypatch.setattr(_model, "repr", counting_repr, raising=False)
    monkeypatch.setattr(nested, "_DECODER", CountingDecoder())
    monkeypatch.setattr(nested_storage, "__init__", counting_nested)
    monkeypatch.setattr(DictStorage, "__init__", counting_dict)
    monkeypatch.setattr(Model, "from_storage", classmethod(counting_read))
    return counts


def _walk(tree: Tree, head: Head) -> int:
    depth = 0
    node = head(tree)
    while node is not None:
        depth += 1
        node = head(node)
    return depth


# a tagged union prints and parses its whole subtree at every level
@pytest.mark.parametrize("shape", sorted(set(SHAPES) - {"union"}))
def test_every_level_adds_the_same_work(work: Work, shape: str) -> None:
    _, head, _ = SHAPES[shape]
    taken: dict[int, dict[str, tuple[int, int, int]]] = {}
    for depth in (4, 8, 16, 32):
        steps = taken[depth] = {}
        work.taken()
        tree = _build(shape, depth)
        steps["build"] = work.taken()
        assert _walk(tree, head) == depth
        steps["walk"] = work.taken()
        tree.model_dump_json()
        steps["dump_json"] = work.taken()
        tree.model_dump()
        steps["dump"] = work.taken()
        blob = pickle.dumps(tree)
        steps["pickle"] = work.taken()
        assert _walk(pickle.loads(blob), head) == depth
        steps["unpickle_and_walk"] = work.taken()
        assert tree == pickle.loads(blob)
        steps["compare"] = work.taken()
    for step, at_four in taken[4].items():
        per_level = [(b - a) // 4 for a, b in zip(at_four, taken[8][step], strict=True)]
        for depth in (8, 16, 32):
            assert taken[depth][step] == tuple(
                a + p * (depth - 4) for a, p in zip(at_four, per_level, strict=True)
            ), step


@pytest.mark.parametrize("shape", ["annotated", "dict", "embed", "optional", "tuple"])
def test_building_and_walking_down_print_and_parse_nothing(
    work: Work, shape: str
) -> None:
    _, head, _ = SHAPES[shape]
    work.taken()
    tree = _build(shape, 32)
    assert work.taken() == (0, 33, 0)
    assert _walk(tree, head) == 32
    assert work.taken()[:2] == (0, 0)


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_deep_model_survives_pickle_and_the_storage_dict(shape: str) -> None:
    _assert_levels_add_the_same_length(shape)
    tree = _build(shape, 32)
    for back in (
        pickle.loads(pickle.dumps(tree)),
        Tree.from_storage_dict(tree.to_storage_dict()),
        Tree.from_storage_dict(_nested_json(tree)),
        tree.with_(name="other").with_(name="n"),
    ):
        assert back == tree
        assert hash(back) == hash(tree)
        assert back.to_storage_dict() == tree.to_storage_dict()


# -- observable output, pinned --------------------------------------------


class Point(dx.Model):
    x: int
    at: tuple[int, ...] = ()
    label: str | None = None


class Scene(dx.Model):
    head: Point
    owned: dx.Embed[Point]
    maybe: Point | None = None
    points: tuple[Point, ...] = ()
    named: dict[str, Point] = dx.field(default_factory=dict[str, Point])
    unique: frozenset[Point] = frozenset()
    rows: tuple[tuple[Point | None, ...], ...] = ()
    inner: Scene | None = None


INNER_SCENE = Scene(head=Point(x=8), owned=Point(x=9), points=(Point(x=10),))
SCENE = Scene(
    head=Point(x=1, at=(1, 2), label="null"),
    owned=Point(x=2),
    maybe=Point(x=3, label="é"),
    points=(Point(x=4), Point(x=5)),
    named={"k": Point(x=6)},
    unique=frozenset({Point(x=7), Point(x=1)}),
    rows=((None, Point(x=1)), ()),
    inner=INNER_SCENE,
)

SCENE_JSON = (
    '{"head": {"x": 1, "at": [1, 2], "label": "null"}, '
    '"owned": {"x": 2, "at": [], "label": null}, "maybe'
    '": {"x": 3, "at": [], "label": "é"}, "points": [{"'
    'x": 4, "at": [], "label": null}, {"x": 5, "at": []'
    ', "label": null}], "named": {"k": {"x": 6, "at": ['
    '], "label": null}}, "unique": [{"x": 1, "at": [], '
    '"label": null}, {"x": 7, "at": [], "label": null}]'
    ', "rows": [[null, {"x": 1, "at": [], "label": null'
    '}], []], "inner": {"head": {"x": 8, "at": [], "lab'
    'el": null}, "owned": {"x": 9, "at": [], "label": n'
    'ull}, "maybe": null, "points": [{"x": 10, "at": []'
    ', "label": null}], "named": {}, "unique": [], "row'
    's": [], "inner": null}}'
)
SCENE_AS_TEXT: dict[str, str] = {
    "head": ('{"x": "1", "at": "[\\"1\\", \\"2\\"]", "label": "null\\\\"}'),
    "owned": ('{"x": "2", "at": "[]", "label": "null"}'),
    "maybe": ('{"x": "3", "at": "[]", "label": "\\u00e9"}'),
    "points": (
        '["{\\"x\\": \\"4\\", \\"at\\": \\"[]\\", \\"label\\": \\"null'
        '\\"}", "{\\"x\\": \\"5\\", \\"at\\": \\"[]\\", \\"label\\": \\'
        '"null\\"}"]'
    ),
    "named": (
        '{"k": "{\\"x\\": \\"6\\", \\"at\\": \\"[]\\", \\"label\\": \\"null\\"}"}'
    ),
    "unique": (
        '["{\\"x\\": \\"1\\", \\"at\\": \\"[]\\", \\"label\\": \\"null'
        '\\"}", "{\\"x\\": \\"7\\", \\"at\\": \\"[]\\", \\"label\\": \\'
        '"null\\"}"]'
    ),
    "rows": (
        '["[\\"null\\", \\"{\\\\\\"x\\\\\\": \\\\\\"1\\\\\\", \\\\\\"at\\\\\\": '
        '\\\\\\"[]\\\\\\", \\\\\\"label\\\\\\": \\\\\\"null\\\\\\"}\\"]", "[]"'
        "]"
    ),
    "inner": (
        '{"head": "{\\"x\\": \\"8\\", \\"at\\": \\"[]\\", \\"label\\"'
        ': \\"null\\"}", "owned": "{\\"x\\": \\"9\\", \\"at\\": \\"['
        ']\\", \\"label\\": \\"null\\"}", "maybe": "null", "poin'
        'ts": "[\\"{\\\\\\"x\\\\\\": \\\\\\"10\\\\\\", \\\\\\"at\\\\\\": \\\\\\"['
        ']\\\\\\", \\\\\\"label\\\\\\": \\\\\\"null\\\\\\"}\\"]", "named": '
        '"{}", "unique": "[]", "rows": "[]", "inner": "null'
        '"}'
    ),
}


def test_dumps_of_embedded_models_are_pinned() -> None:
    assert SCENE.model_dump_json() == SCENE_JSON
    assert SCENE.model_dump() == {
        "head": {"x": 1, "at": (1, 2), "label": "null"},
        "owned": {"x": 2, "at": (), "label": None},
        "maybe": {"x": 3, "at": (), "label": "é"},
        "points": (Point(x=4), Point(x=5)),
        "named": {"k": Point(x=6)},
        "unique": frozenset({Point(x=1), Point(x=7)}),
        "rows": ((None, Point(x=1)), ()),
        "inner": {
            "head": {"x": 8, "at": (), "label": None},
            "owned": {"x": 9, "at": (), "label": None},
            "maybe": None,
            "points": (Point(x=10),),
            "named": {},
            "unique": frozenset(),
            "rows": (),
            "inner": None,
        },
    }


def test_reads_of_embedded_models_are_pinned() -> None:
    assert (SCENE.head.x, SCENE.head.at, SCENE.head.label) == (1, (1, 2), "null")
    assert SCENE.owned == Point(x=2)
    assert SCENE.maybe == Point(x=3, label="é")
    assert SCENE.points == (Point(x=4), Point(x=5))
    assert SCENE.named == {"k": Point(x=6)}
    assert SCENE.unique == {Point(x=7), Point(x=1)}
    assert SCENE.rows == ((None, Point(x=1)), ())
    assert SCENE.inner == INNER_SCENE
    assert SCENE.inner is not None
    assert SCENE.inner.inner is None


def test_both_validation_paths_restore_the_pinned_scene() -> None:
    assert Scene.model_validate_json(SCENE_JSON) == SCENE
    assert Scene.model_validate(json.loads(SCENE_JSON)) == SCENE
    decoded = {name: getattr(SCENE, name) for name in Scene.__field_specs__}
    assert Scene.model_validate(decoded) == SCENE


def test_a_model_that_holds_no_model_is_stored_as_its_encoded_fields() -> None:
    assert Scene(head=Point(x=1), owned=Point(x=2)).to_storage_dict()["head"] == (
        '{"x": "1", "at": "[]", "label": "null"}'
    )


type Entry = tuple[tuple[str | int, ...], str, str]

GOOD: dict[str, JsonValue] = {"x": 1}
BAD: dict[str, JsonValue] = {"x": "z"}
INT_ERROR = "expected int, got str"
INVALID: dict[str, tuple[dict[str, JsonValue], list[Entry]]] = {
    "head": ({"head": BAD}, [(("head", "x"), "type_error", INT_ERROR)]),
    "missing": (
        {"head": {}},
        [(("head", "x"), "missing_required", "required field 'x' not supplied")],
    ),
    "maybe": ({"maybe": BAD}, [(("maybe", "x"), "type_error", INT_ERROR)]),
    "tuple": (
        {"points": [GOOD, BAD]},
        [(("points", 1, "x"), "type_error", INT_ERROR)],
    ),
    "dict": (
        {"named": {"a": GOOD, "b": BAD}},
        [(("named", "b", "x"), "type_error", INT_ERROR)],
    ),
    "frozenset": ({"unique": [BAD]}, [(("unique", "x"), "type_error", INT_ERROR)]),
    "nested": (
        {"rows": [[None, BAD]]},
        [(("rows", 0, 1, "x"), "type_error", INT_ERROR)],
    ),
    "deep": (
        {"inner": {"head": GOOD, "owned": GOOD, "points": [GOOD, BAD]}},
        [(("inner", "points", 1, "x"), "type_error", INT_ERROR)],
    ),
}


# a dict is not hashable, so an invalid set element only arrives as JSON
@pytest.mark.parametrize(
    ("path", "name"),
    [
        *(("model_validate", name) for name in sorted(set(INVALID) - {"frozenset"})),
        *(("model_validate_json", name) for name in sorted(INVALID)),
    ],
)
def test_an_invalid_embedded_model_is_located(path: str, name: str) -> None:
    payload, expected = INVALID[name]
    full: dict[str, JsonValue] = {"head": GOOD, "owned": GOOD, **payload}
    with pytest.raises(dx.ValidationError) as info:
        if path == "model_validate":
            Scene.model_validate(full)
        else:
            Scene.model_validate_json(json.dumps(full))
    assert info.value.model is Scene
    assert [(e.loc, e.type, e.msg) for e in info.value.entries] == expected


# -- nested Models stored as text ------------------------------------------
#
# In this form a field that holds Models sits inside a stored Model as its
# own stored text, in a JSON string. The literals below are that form.


class Hue(enum.Enum):
    RED = "red"


class Level(enum.IntEnum):
    LOW = 1


type Json = str | int | float | bool | None | tuple["Json", ...] | dict[str, "Json"]
type Ast = int | Point | tuple["Ast", ...]


class Shape(dx.TaggedUnion, discriminator="kind"):
    """A root for the union-typed fields below."""


class Dot(Shape):
    label: str | None = None
    kind: Literal["dot"] = "dot"


class Other(dx.TaggedUnion, discriminator="kind"):
    """A second root sharing the discriminator."""


class Odd(Other):
    n: int
    kind: Literal["odd"] = "odd"


class Kinds(dx.Model):
    """One field per translation, with the values that are easy to misread."""

    text: str = "x"
    text_null: str = "null"
    text_quoted: str = '"x"'
    text_digits: str = "3"
    text_brace: str = "{}"
    integer: int = 3
    real: float = 1.5
    truth: bool = True
    falsity: bool = False
    raw: bytes = b"\x00\xff"
    decimal: Decimal = Decimal("1.10")
    moment: datetime = datetime(2026, 1, 2, 3, 4, 5)
    day: date = date(2026, 1, 2)
    clock: time = time(3, 4, 5)
    uuid: UUID = UUID(int=7)
    path: Path = Path("a/b")
    hue: Hue = Hue.RED
    level: Level = Level.LOW
    literal: Literal["p", "q"] = "p"
    literal_int: Literal[1, 2] = 2
    bounded: Annotated[int, Ge(0)] = 4
    ref: dx.Ref[Point] = "p1"
    maybe_none: str | None = None
    maybe_text: str | None = "x"
    maybe_null: str | None = "null"
    maybe_escaped: str | None = "null\\"
    maybe_quoted: str | None = '"x"'
    maybe_int: int | None = 3
    maybe_int_none: int | None = None
    maybe_truth: bool | None = True
    maybe_moment: datetime | None = datetime(2026, 1, 2)
    maybe_literal: Literal["null"] | None = "null"
    either: str | int = "x"
    either_digits: str | int = "3"
    either_int: str | int = 3
    either_truth: bool | int = True
    either_none: str | int | None = None
    either_text: str | int | None = "x"
    either_null: str | int | None = "null"
    either_real: float | str | None = 1.5
    texts: tuple[str, ...] = ("a", "null", '"')
    maybe_texts: tuple[str | None, ...] | None = ("null", None)
    unions: tuple[str | int | None, ...] = ("x", 1, None)
    flags: frozenset[str] = frozenset({"a", "null"})
    mapping: dict[str, str | None] = dx.field(
        default_factory=lambda: {"a": None, "b": "null"}
    )
    tree: Json = dx.field(default_factory=lambda: {"a": (1, "x", None)})
    tree_text: Json = "x"
    tree_none: Json = None
    ast: Ast = dx.field(default_factory=lambda: (1, Point(x=1)))
    shape: Shape = dx.field(default_factory=Dot)
    maybe_shape: Shape | None = dx.field(default_factory=lambda: Dot(label="x"))
    shapes: tuple[Shape, ...] = dx.field(default_factory=lambda: (Dot(),))
    roots: Shape | Other = dx.field(default_factory=lambda: Odd(n=1))
    root: dx.Embed[Shape] = dx.field(default_factory=lambda: Dot(label="null"))
    point: Point = dx.field(default_factory=lambda: Point(x=1))
    maybe_point: Point | None = None
    points: tuple[Point | None, ...] = dx.field(
        default_factory=lambda: (Point(x=1), None)
    )


class Holder(dx.Model):
    """Holds ``Kinds`` in every shape."""

    one: Kinds | None = None
    owned: dx.Embed[Kinds] | None = None
    many: tuple[Kinds, ...] = ()
    table: dict[str, Kinds] = dx.field(default_factory=dict[str, Kinds])
    bag: frozenset[Kinds] = frozenset()
    grid: tuple[tuple[Kinds | None, ...], ...] = ()
    down: Holder | None = None


KINDS_AS_TEXT: dict[str, str] = {
    "text": ("x"),
    "text_null": ("null"),
    "text_quoted": ('"x"'),
    "text_digits": ("3"),
    "text_brace": ("{}"),
    "integer": ("3"),
    "real": ("1.5"),
    "truth": ("true"),
    "falsity": ("false"),
    "raw": ("00ff"),
    "decimal": ("1.10"),
    "moment": ("2026-01-02T03:04:05"),
    "day": ("2026-01-02"),
    "clock": ("03:04:05"),
    "uuid": ("00000000-0000-0000-0000-000000000007"),
    "path": ("a/b"),
    "hue": ('"red"'),
    "level": ("1"),
    "literal": ("p"),
    "literal_int": ("2"),
    "bounded": ("4"),
    "ref": ("p1"),
    "maybe_none": ("null"),
    "maybe_text": ("x"),
    "maybe_null": ("null\\"),
    "maybe_escaped": ("null\\\\"),
    "maybe_quoted": ('"x"'),
    "maybe_int": ("3"),
    "maybe_int_none": ("null"),
    "maybe_truth": ("true"),
    "maybe_moment": ("2026-01-02T00:00:00"),
    "maybe_literal": ("null\\"),
    "either": ('"x"'),
    "either_digits": ('"3"'),
    "either_int": ("3"),
    "either_truth": ("true"),
    "either_none": ("null"),
    "either_text": ('"x"'),
    "either_null": ('"null"'),
    "either_real": ("1.5"),
    "texts": ('["a", "null", "\\""]'),
    "maybe_texts": ('["null\\\\", "null"]'),
    "unions": ('["\\"x\\"", "1", "null"]'),
    "flags": ('["a", "null"]'),
    "mapping": ('{"a": "null", "b": "null\\\\"}'),
    "tree": ('{"a": [1, "x", null]}'),
    "tree_text": ('"x"'),
    "tree_none": ("null"),
    "ast": (
        '{"Ast_tuple": [{"Ast_int": 1}, {"Ast_point": {"x":'
        ' 1, "at": [], "label": null}}]}'
    ),
    "shape": ('{"label": null, "kind": "dot"}'),
    "maybe_shape": ('{"label": "x", "kind": "dot"}'),
    "shapes": ('["{\\"label\\": null, \\"kind\\": \\"dot\\"}"]'),
    "roots": ('{"n": 1, "kind": "odd"}'),
    "root": ('{"label": "null\\\\", "kind": "dot"}'),
    "point": ('{"x": "1", "at": "[]", "label": "null"}'),
    "maybe_point": ("null"),
    "points": (
        '["{\\"x\\": \\"1\\", \\"at\\": \\"[]\\", \\"label\\": \\"null\\"}", "null"]'
    ),
}


def _holders_as_text() -> tuple[Holder, dict[str, str]]:
    """Return a two-level holder and its storage with nested Models as text."""
    kinds = Kinds()
    text = json.dumps(KINDS_AS_TEXT)
    holder = Holder(
        one=kinds,
        owned=kinds,
        many=(kinds, kinds),
        table={"k": kinds},
        bag=frozenset({kinds}),
        grid=((None, kinds), ()),
    )
    storage = {
        "one": text,
        "owned": text,
        "many": json.dumps([text, text]),
        "table": json.dumps({"k": text}),
        "bag": json.dumps([text]),
        "grid": json.dumps([json.dumps(["null", text]), json.dumps([])]),
        "down": "null",
    }
    outer = holder.with_(down=holder)
    return outer, {**storage, "down": json.dumps(storage)}


def test_the_text_form_covers_every_kind_of_field() -> None:
    assert list(KINDS_AS_TEXT) == list(Kinds.__field_specs__)


@pytest.mark.parametrize("fname", sorted(Kinds.__field_specs__))
def test_text_inside_text_is_read_to_the_same_value(fname: str) -> None:
    expected = getattr(Kinds(), fname)
    holder = Holder.from_storage_dict(_holders_as_text()[1])
    down = holder.down
    assert down is not None
    for level in (holder, down):
        for kinds in (
            level.one,
            level.owned,
            *level.many,
            level.table["k"],
            *level.bag,
            level.grid[0][1],
        ):
            value = getattr(kinds, fname)
            assert value == expected
            assert type(value) is type(expected)


def test_text_inside_text_restores_an_equal_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder, as_text = _holders_as_text()

    def text_state(self: Holder) -> dict[str, str]:
        del self
        return as_text

    with monkeypatch.context() as patch:
        patch.setattr(Holder, "__getstate__", text_state)
        blob = pickle.dumps(holder)
    assert hash(pickle.loads(blob)) == hash(holder)
    for back in (pickle.loads(blob), Holder.from_storage_dict(as_text)):
        assert back == holder
        assert hash(back) == hash(holder)
        assert back.to_storage_dict() == holder.to_storage_dict()
        assert back.model_dump_json() == holder.model_dump_json()


def test_scene_stored_as_text_inside_text_is_read() -> None:
    back = Scene.from_storage_dict(SCENE_AS_TEXT)
    assert back == SCENE
    assert back.model_dump_json() == SCENE_JSON


def test_a_frozenset_stored_as_text_takes_the_encoders_order() -> None:
    # the two members sort one way as text inside text and the other as JSON
    plans: tuple[Plan, ...] = (("n", None, (), {}), ("n", None, (_LEAF,), {}))
    tree = Tree(bag=frozenset(_as_tree(plan) for plan in plans))
    texts = sorted(json.dumps(_as_text(plan)) for plan in plans)
    back = Tree.from_storage_dict({**tree.to_storage_dict(), "bag": json.dumps(texts)})
    assert back == tree
    assert back.to_storage_dict() == tree.to_storage_dict()


# an arbitrary tree as nested tuples: name, optional child, tuple, dict
type Plan = tuple[str, Plan | None, tuple[Plan, ...], Mapping[str, Plan]]


_LEAF: Plan = ("leaf", None, (), {})


def _as_tree(plan: Plan) -> Tree:
    name, one, many, table = plan
    return Tree(
        name=name,
        one=None if one is None else _as_tree(one),
        many=tuple(_as_tree(p) for p in many),
        table={k: _as_tree(p) for k, p in table.items()},
    )


def _as_text(plan: Plan) -> dict[str, str]:
    """Return the storage of ``_as_tree(plan)`` with nested Models as text."""
    name, one, many, table = plan
    return {
        **Tree().to_storage_dict(),
        "name": name,
        "one": "null" if one is None else json.dumps(_as_text(one)),
        "many": json.dumps([json.dumps(_as_text(p)) for p in many]),
        "table": json.dumps({k: json.dumps(_as_text(p)) for k, p in table.items()}),
    }


_names = st.text(max_size=4) | st.sampled_from(["null", '"', "\\", "{}", "[]"])
_plans: st.SearchStrategy[Plan] = st.recursive(
    st.tuples(_names, st.none(), st.just(()), st.just({})),
    lambda inner: st.tuples(
        _names,
        st.none() | inner,
        st.lists(inner, max_size=2).map(tuple),
        st.dictionaries(_names, inner, max_size=2),
    ),
    max_leaves=6,
)


@given(_plans)
@settings(max_examples=60, deadline=None)
def test_storage_round_trips_from_every_form(plan: Plan) -> None:
    tree = _as_tree(plan)
    for back in (
        Tree.from_storage_dict(tree.to_storage_dict()),
        Tree.from_storage_dict(_nested_json(tree)),
        Tree.from_storage_dict(_as_text(plan)),
        Tree.from_wire_dict(tree.to_wire_dict()),
        pickle.loads(pickle.dumps(tree)),
        Tree.model_validate_json(tree.model_dump_json()),
    ):
        assert back == tree
        assert back.to_storage_dict() == tree.to_storage_dict()


def test_an_unregistered_variant_keeps_its_stored_fields() -> None:
    tree = Tree(part=Branch(tree=Tree(name="a"), trees=(Tree(name="b"),)))
    stored = tree.to_storage_dict()
    variants = cast("dict[str, type[Part]]", Part.__variants__)
    branch = variants.pop("branch")
    try:
        part = tree.part
        assert type(part) is Part
        moved = Tree(part=part).to_storage_dict()
    finally:
        variants["branch"] = branch
    assert Tree.from_storage_dict(moved) == tree
    assert Tree.from_storage_dict(moved).to_storage_dict() == stored


def test_a_variant_registered_after_its_value_was_read_is_equal() -> None:
    branch = Branch(tree=Tree(name="a"), trees=(Tree(name="b"),))
    tree = Tree(part=branch)
    back = Tree.from_storage_dict(tree.to_storage_dict())
    variants = cast("dict[str, type[Part]]", Part.__variants__)
    late = pickle.loads(pickle.dumps(tree))
    del variants["branch"]
    try:
        assert type(late.part) is Part
        assert hash(late.part) == hash(late.part)
    finally:
        variants["branch"] = Branch
    assert late.part == back.part == branch
    assert hash(late.part) == hash(branch)
    assert late.part.trees == branch.trees


def test_the_order_of_a_dicts_keys_is_part_of_its_value() -> None:
    a, b = Tree(name="a"), Tree(name="b")
    one = Tree(table={"a": a, "b": b})
    other = Tree(table={"b": b, "a": a})
    assert one != other
    assert one == Tree(table={"a": a, "b": b})


@pytest.mark.parametrize(
    ("fname", "value"),
    [
        ("one", 3),
        ("many", {}),
        ("many", "{}"),
        ("table", []),
        ("bag", 3),
        ("grid", ["{}"]),
        ("name", None),
        ("owned", "[]"),
    ],
)
def test_a_value_in_neither_stored_form_is_refused(
    fname: str, value: JsonValue
) -> None:
    items: dict[str, JsonValue] = {**Tree().to_storage_dict(), fname: value}
    with pytest.raises(dx.ValidationError) as info:
        Tree.from_storage_dict(items)
    assert info.value.model is Tree
    (entry,) = info.value.entries
    assert (entry.loc, entry.type) == ((fname,), "type_error")
    assert entry.msg.startswith("expected ")


def test_malformed_text_inside_text_is_located() -> None:
    items = Tree().to_storage_dict()
    items["one"] = json.dumps({**items, "one": json.dumps({**items, "many": "{}"})})
    with pytest.raises(dx.ValidationError) as info:
        Tree.from_storage_dict(items)
    assert [(e.loc, e.type, e.msg) for e in info.value.entries] == [
        (("one", "one", "many"), "type_error", "expected JSON list, got dict")
    ]


# -- opaque and computed fields of an embedded Model -----------------------


class Handle:
    """A value with no stored form."""


class Wired(dx.Model):
    handle: Handle = dx.field(opaque=True)
    name: str = "w"


class Rack(dx.Model):
    bare: Wired
    owned: dx.Embed[Wired]
    many: tuple[Wired, ...] = ()
    down: Rack | None = None


def test_only_the_opaque_field_of_an_embedded_model_is_lost() -> None:
    """A plain Model field and ``Embed`` read every field that has a stored form."""
    wired = Wired(handle=Handle(), name="a")
    rack = Rack(bare=wired, owned=wired, many=(wired,))
    rack = Rack(bare=wired, owned=wired, down=rack)
    assert rack.down is not None
    for read in (rack.bare, rack.owned, rack.down.bare, rack.down.many[0]):
        assert read.name == "a"
        with pytest.raises(KeyError, match="handle"):
            read.handle  # noqa: B018
    assert rack.model_dump()["bare"] == {"handle": None, "name": "a"}


class Ratio(dx.Model):
    top: int
    bottom: int

    @dx.computed
    def value(self) -> float:
        return self.top / self.bottom


class Report(dx.Model):
    ratio: Ratio
    ratios: tuple[Ratio, ...] = ()


def test_storing_a_model_does_not_evaluate_its_computed_fields() -> None:
    report = Report(
        ratio=Ratio(top=1, bottom=0),
        ratios=(Ratio(top=1, bottom=0),),
    )
    assert report.ratio.bottom == 0
    with pytest.raises(ZeroDivisionError):
        report.ratio.value  # noqa: B018
    assert report.to_storage_dict()["ratio"] == '{"top": "1", "bottom": "0"}'
