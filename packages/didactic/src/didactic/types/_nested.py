"""How a field that holds Models is stored: as the storage of those Models.

A field of any other type is stored as its encoded text. A field that holds
Models (an embedded Model, or a container of them) is stored as a *node*: the
storage of each embedded Model, shared with the Model it came from, inside a
list or dict that mirrors the container. Building an outer Model, reading an
inner one, and walking down a tree then neither print nor parse anything.

The text of such a field is printed when it is asked for, by pickling or by
[to_storage_dict][didactic.api.Model.to_storage_dict]: each embedded Model is
a JSON object of its fields, where a field that holds Models contributes JSON
and any other field contributes its encoded text as a JSON string. A string
is therefore always text, and a reader takes a field that holds Models in
either form without having to guess.

See Also
--------
didactic.types._types : builds the [NestedForm][] of a type.
didactic.models._storage : the storage of a Model that holds no Models.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import blake2b
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from didactic.models._storage import ModelStorage
    from didactic.types._typing import Encoded, FieldValue, JsonObject, JsonValue


type Node = ModelStorage | list[Node] | OrderedDict[str, Node] | None
"""The stored value of a field that holds Models.

An ``OrderedDict`` compares by the order of its keys as well, as the text of
a ``dict[str, M]`` field does.
"""

type Stored = Encoded | Node
"""One field of a [NestedStorage][didactic.types._nested.NestedStorage]."""


@dataclass(frozen=True, slots=True)
class NestedForm:
    """How values of a type that holds Models convert to and from nodes.

    Parameters
    ----------
    encode
        Validates a value and returns its node.
    decode
        Returns the value a node stores.
    read
        Returns the node of a stored value, given its text or its JSON.
    from_wire
        Returns the node of a previously validated value, given the JSON
        ``model_dump_json`` writes for it.
    show
        Prints a node as the field's stored text, given how to print the
        storage of one Model.
    """

    encode: Callable[[FieldValue], Node]
    decode: Callable[[Node], FieldValue]
    read: Callable[[JsonValue], Node]
    from_wire: Callable[[JsonValue], Node]
    show: Callable[[Node, Callable[[ModelStorage], str]], Encoded]

    def text(self, node: Node) -> Encoded:
        """Return the stored text of a node.

        Parameters
        ----------
        node
            A node of this form.

        Returns
        -------
        str
            The text ``read`` takes back to an equal node.
        """
        return self.show(node, _full_text)

    def encode_text(self, value: FieldValue) -> Encoded:
        """Validate a value and return its stored text.

        Parameters
        ----------
        value
            The value to store.

        Returns
        -------
        str
            The text of the value's node.
        """
        return self.text(self.encode(value))

    def decode_text(self, text: Encoded) -> FieldValue:
        """Return the value a stored text holds.

        Parameters
        ----------
        text
            The stored text.

        Returns
        -------
        FieldValue
            The value of the node ``read`` returns for it.
        """
        return self.decode(self.read(text))

    def wire_text(self, value: JsonValue) -> Encoded:
        """Return the stored text of a validated value given its wire JSON.

        Parameters
        ----------
        value
            The JSON ``model_dump_json`` writes for the value.

        Returns
        -------
        str
            The text of the node ``from_wire`` returns for it.
        """
        return self.text(self.from_wire(value))

    def in_order(self, nodes: Iterable[Node]) -> list[Node]:
        """Return the members of a stored set in their canonical order.

        Parameters
        ----------
        nodes
            The members, each a node of this form.

        Returns
        -------
        list
            The members sorted by their text, in which a digest stands for
            each Model below the first level so that the cost of a member
            does not grow with the tree beneath it.
        """
        return sorted(nodes, key=lambda node: self.show(node, _brief_text))


class NestedStorage:
    """Storage of a Model with fields that hold Models.

    Satisfies [ModelStorage][didactic.models._storage.ModelStorage]. The
    embedded Models' storages are shared, never copied, and no field changes
    its value once stored.

    Parameters
    ----------
    items
        The stored value of each field: the text of a field that holds no
        Models, and the node, text, or JSON of one that does.
    nodes
        The node of each field that holds Models and has been read; the
        others are read from ``items`` when they are asked for. Pass
        ``items`` itself if it maps every such field to its node. The storage
        takes ownership of both mappings.
    forms
        The form of each field that holds Models, by field name.
    """

    __slots__ = ("_cache", "_forms", "_items", "_nodes")

    def __init__(
        self,
        items: Mapping[str, Stored],
        nodes: dict[str, Node],
        forms: Mapping[str, NestedForm],
    ) -> None:
        self._items = items
        self._nodes = nodes
        self._forms = forms
        self._cache: _Derived | None = None

    def get(self, name: str) -> Encoded:
        """Return the encoded text of one field, as stored if it has not been read.

        Parameters
        ----------
        name
            The field name.

        Returns
        -------
        str
            The stored text; that of a field that holds Models is printed.

        Raises
        ------
        KeyError
            If the field is not stored.
        """
        value = self._items[name]
        if isinstance(value, str):
            return value
        return self._texts()[name]

    def node(self, name: str, form: NestedForm) -> Node:
        """Return the node of a field that holds Models.

        Parameters
        ----------
        name
            The field name.
        form
            The form of the field's type.

        Returns
        -------
        Node
            The node. A field that has not been read is read on the first
            call and its node kept.

        Raises
        ------
        KeyError
            If the field is not stored.
        TypeError or ValueError
            If the field has not been read and is not a stored value of its
            type.
        """
        nodes = self._nodes
        if name in nodes:
            return nodes[name]
        # an unread item is text or JSON, both of which ``read`` takes
        node = nodes[name] = form.read(cast("JsonValue", self._items[name]))
        return node

    def replaced(self, changes: Mapping[str, Stored]) -> NestedStorage:
        """Return a new storage with ``changes`` overlaid.

        Parameters
        ----------
        changes
            The text or node of each changed field.

        Returns
        -------
        NestedStorage
            A new storage that shares the unchanged fields.
        """
        items = {**self.entries(), **changes}
        return NestedStorage(items, cast("dict[str, Node]", items), self._forms)

    def names(self) -> Iterable[str]:
        """Iterate over the stored field names.

        Returns
        -------
        Iterable
            The names, in stored order.
        """
        return iter(self._items)

    def to_dict(self) -> dict[str, Encoded]:
        """Return the encoded text of every field.

        Returns
        -------
        dict
            ``{field_name: encoded_value}``.
        """
        return self._texts().copy()

    def entries(self) -> Mapping[str, Stored]:
        """Return the stored value of every field, with its nodes read.

        Returns
        -------
        dict
            The storage's own mapping, not a copy. A field the Model does not
            declare keeps the JSON or text it was stored as.
        """
        if self._nodes is self._items:
            return self._items
        derived = self._derived()
        if derived.entries is None:
            entries = dict(self._items)
            for name, form in self.forms_of_fields():
                entries[name] = self.node(name, form)
            derived.entries = entries
        return derived.entries

    def forms_of_fields(self) -> Iterable[tuple[str, NestedForm]]:
        """Iterate over the stored fields that hold Models.

        Returns
        -------
        Iterable
            Pairs of a field name and the form of its type.
        """
        return [(name, f) for name, f in self._forms.items() if name in self._items]

    def digest(self) -> str:
        """Return a digest of the storage's text, computed once.

        Returns
        -------
        str
            A digest built from those of the embedded Models' storages, so
            that its cost does not include theirs. It does not depend on the
            process that computes it.
        """
        derived = self._derived()
        if derived.digest is None:
            derived.digest = _digest_text(_brief_text(self))
        return derived.digest

    def _derived(self) -> _Derived:
        """Return the record of values computed from the storage."""
        if self._cache is None:
            self._cache = _Derived()
        return self._cache

    def _texts(self) -> dict[str, Encoded]:
        """Return the encoded text of every field, printed once."""
        derived = self._derived()
        if derived.texts is None:
            forms = self._forms
            texts: dict[str, Encoded] = {}
            for name, value in self.entries().items():
                form = forms.get(name)
                if form is not None:
                    texts[name] = form.text(cast("Node", value))
                elif isinstance(value, str):
                    texts[name] = value
                else:
                    texts[name] = json.dumps(_plain(value))
            derived.texts = texts
        return derived.texts

    def __eq__(self, other: object) -> bool:
        """Two storages are equal iff every field has the same text."""
        # ``object`` is the dunder convention of ``CONTRIBUTING.md``
        if self is other:
            return True
        if not isinstance(other, NestedStorage):
            return NotImplemented
        if self._forms is not other._forms:
            # one side may hold as JSON what the other holds as nodes
            return _plain(self) == _plain(other)
        return self.entries() == other.entries()

    def __hash__(self) -> int:
        """Hash by the canonical item set; computed once."""
        derived = self._derived()
        if derived.hash is None:
            derived.hash = _hash_items(self.entries())
        return derived.hash

    def __repr__(self) -> str:
        """Compact dict-style repr."""
        return f"NestedStorage({self.to_dict()!r})"


class _Derived:
    """What a [NestedStorage][] computes from its fields, each at most once."""

    __slots__ = ("digest", "entries", "hash", "texts")

    def __init__(self) -> None:
        self.digest: str | None = None
        self.entries: dict[str, Stored] | None = None
        self.hash: int | None = None
        self.texts: dict[str, Encoded] | None = None


def first_malformed(storage: ModelStorage) -> tuple[tuple[str, ...], str] | None:
    """Read every field that holds Models, at every depth, until one fails.

    Parameters
    ----------
    storage
        The storage to read.

    Returns
    -------
    tuple or None
        The path of field names to the first field that is not a stored
        value of its type, with the reason; ``None`` if there is none.
    """
    if not isinstance(storage, NestedStorage):
        for name, value in storage.to_dict().items():
            reason = not_text(value)
            if reason is not None:
                return (name,), reason
        return None
    for name, form in storage.forms_of_fields():
        try:
            node = storage.node(name, form)
        except (TypeError, ValueError) as exc:
            return (name,), str(exc)
        for inner in _storages(node):
            found = first_malformed(inner)
            if found is not None:
                path, reason = found
                return (name, *path), reason
    return None


def not_text(value: JsonValue) -> str | None:
    """Return why a stored value is not text, or ``None`` if it is.

    Parameters
    ----------
    value
        The stored value of a field that holds no Models.

    Returns
    -------
    str or None
        The reason, for an error message.
    """
    if isinstance(value, str):
        return None
    return f"expected stored text, got {type(value).__name__}"


def _storages(node: Node) -> Iterable[ModelStorage]:
    """Iterate over the storages of the Models a node holds directly."""
    if node is None:
        return
    if isinstance(node, (list, dict)):
        for item in node if isinstance(node, list) else node.values():
            yield from _storages(item)
        return
    yield node


def _entries(value: ModelStorage | dict[str, Node]) -> Mapping[str, Stored]:
    """Return the fields of a storage, or the items of a dict."""
    if isinstance(value, dict):
        return value
    return value.entries() if isinstance(value, NestedStorage) else value.to_dict()


def _hash_items(items: Mapping[str, Stored]) -> int:
    """Hash fields as ``DictStorage`` does, with a hash in place of a node."""
    return hash(
        tuple(
            sorted(
                (name, value if isinstance(value, str) else _hash(value))
                for name, value in items.items()
            )
        )
    )


def _hash(value: Stored) -> int:
    """Hash a stored value; equal texts hash equal."""
    if value is None or isinstance(value, str):
        return hash(value)
    if isinstance(value, list):
        return hash(tuple([_hash(item) for item in value]))
    if isinstance(value, dict):
        return _hash_items(value)
    return hash(value)


def _plain(value: Stored) -> JsonValue:
    """Return the JSON a stored value contributes to the text around it."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, (dict, NestedStorage)):
        return {name: _plain(item) for name, item in _entries(value).items()}
    return cast("JsonValue", value.to_dict())


def _full_text(storage: ModelStorage) -> str:
    """Return the text of a Model's storage inside the field that holds it."""
    if isinstance(storage, NestedStorage):
        return json.dumps(_plain(storage))
    return json.dumps(storage.to_dict())


def _brief_text(storage: ModelStorage) -> str:
    """Return the text of a storage with a digest for each value it nests.

    The storage of a Model that holds no Models nests nothing, so this is its
    full text.
    """
    return json.dumps({name: _brief(v) for name, v in _entries(storage).items()})


def _brief(value: Stored) -> JsonValue:
    """Return a stored value with a digest in place of each Model it holds.

    A digest sits in a list of its own, which keeps it apart from text.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, list):
        return [_brief(item) for item in value]
    if isinstance(value, dict):
        return {name: _brief(item) for name, item in value.items()}
    if isinstance(value, NestedStorage):
        return [value.digest()]
    return [_digest_text(_brief_text(value))]


def _digest_text(text: str) -> str:
    """Return the digest of a text."""
    return blake2b(text.encode(), digest_size=32).hexdigest()


_DECODER = json.JSONDecoder()


def _parse(text: str) -> JsonValue:
    """Parse stored text, which has no whitespace around it to look for."""
    try:
        value, end = _DECODER.raw_decode(text)
    except json.JSONDecodeError:
        end = -1
        value = None
    # ``json.loads`` accepts surrounding whitespace and raises otherwise
    return cast("JsonValue", value if end == len(text) else json.loads(text))


def as_object(value: JsonValue, owner: str) -> JsonObject:
    """Return stored JSON as an object, parsing it if it is text.

    Parameters
    ----------
    value
        A stored value's text or JSON.
    owner
        What the value is stored for, to name in the error.

    Returns
    -------
    dict
        The JSON object.

    Raises
    ------
    TypeError
        If the value is not a JSON object.
    json.JSONDecodeError
        If the value is text that is not JSON.
    """
    parsed: JsonValue = _parse(value) if isinstance(value, str) else value
    if not isinstance(parsed, dict):
        msg = f"expected JSON object for {owner}; got {type(parsed).__name__}"
        raise TypeError(msg)
    return parsed


def as_list(value: JsonValue) -> list[JsonValue]:
    """Return stored JSON as a list, parsing it if it is text.

    Parameters
    ----------
    value
        A stored value's text or JSON.

    Returns
    -------
    list
        The JSON array.

    Raises
    ------
    TypeError
        If the value is not a JSON array.
    json.JSONDecodeError
        If the value is text that is not JSON.
    """
    parsed: JsonValue = _parse(value) if isinstance(value, str) else value
    if not isinstance(parsed, list):
        msg = f"expected JSON list, got {type(parsed).__name__}"
        raise TypeError(msg)
    return parsed


__all__ = [
    "NestedForm",
    "NestedStorage",
    "Node",
    "Stored",
    "as_list",
    "as_object",
    "first_malformed",
    "not_text",
]
