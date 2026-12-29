"""The ``ModelMeta`` metaclass: class-as-Theory derivation.

``ModelMeta`` runs at class-creation time. It reads each annotated field,
classifies its type, extracts ``Annotated[...]`` metadata, and produces a
[FieldSpec][didactic.api.FieldSpec] per field. The specs are cached on the
class as ``__field_specs__``.

The Theory-derivation step (constraints, edges, axioms, colimits) is
isolated to [didactic.theory._theory][] so the storage backend can swap from
the dict-backed stand-in to a panproto.Schema-backed one without
touching the rest of the codebase.

Notes
-----
The metaclass uses the ``@dataclass_transform`` decorator (PEP 681) to
tell type checkers that derived classes synthesise an ``__init__``
accepting each annotated field. Flags applied:
``eq_default=True``, ``order_default=False``, ``kw_only_default=True``,
``frozen_default=True``, ``field_specifiers=(Field, field)``. The
``kw_only_default=True`` flag matches the runtime ``Model.__init__``,
which only accepts keyword arguments (no positional construction);
without it, type checkers reject any subclass that adds a
non-default field after a parent's default-bearing field, which
is the natural shape for a base-with-id-and-timestamps and
domain-specific subclasses.
"""

from __future__ import annotations

# annotationlib is the 3.14+ home for safe annotation reading
import annotationlib
import contextlib
import sys
from typing import (
    TYPE_CHECKING,
    ForwardRef,
    TypeVar,
    cast,
    dataclass_transform,
    get_args,
)

from didactic.axioms._axioms import collect_class_axioms
from didactic.fields._computed import computed_field_names
from didactic.fields._derived import derived_field_names
from didactic.fields._fields import (
    MISSING,
    Field,
    FieldSpec,
    field,
    read_annotated_metadata,
)
from didactic.models._config import DEFAULT_CONFIG, ExtraPolicy, ModelConfig
from didactic.types._types import TypeForm, classify, make_opaque_translation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import panproto

    from didactic.axioms._axioms import Axiom
    from didactic.models._model import Model
    from didactic.types._nested import NestedForm
    from didactic.types._typing import (
        DefaultOrMissing,
        Encoded,
        FieldValue,
        JsonValue,
        Opaque,
    )


type FieldReader = tuple[Callable[[Encoded], FieldValue] | None, NestedForm | None]
"""A field's text decoder (``None`` if it is opaque) and its nested form."""


def _deferred_encode(_: FieldValue) -> str:
    """Refuse to encode TypeVar-annotated fields on a non-parameterised generic.

    Generic Models cannot be instantiated until subclassed with concrete
    types. Hitting this encoder means the user tried to construct the
    abstract base directly; we surface the limitation as a TypeError.
    """
    msg = (
        "cannot encode a TypeVar-annotated field; the class is generic "
        "and must be parameterised (subclass with concrete types) before "
        "construction"
    )
    raise TypeError(msg)


def _deferred_decode(_: str) -> FieldValue:
    """Refuse to decode TypeVar-annotated fields on a non-parameterised generic.

    Counterpart to [_deferred_encode][didactic.models._meta._deferred_encode].
    """
    msg = (
        "cannot decode a TypeVar-annotated field; the class is generic "
        "and must be parameterised before any value can round-trip"
    )
    raise TypeError(msg)


def _deferred_from_json(_: JsonValue) -> FieldValue:
    """Refuse to coerce JSON values on TypeVar-annotated generic fields.

    Counterpart to [_deferred_decode][didactic.models._meta._deferred_decode]
    with the ``(JsonValue) -> FieldValue`` signature ``TypeTranslation.from_json``
    expects.
    """
    msg = (
        "cannot coerce a TypeVar-annotated field from JSON; the class is "
        "generic and must be parameterised before any value can round-trip"
    )
    raise TypeError(msg)


def _annotation_contains_typevar(annotation: object, depth: int = 0) -> bool:
    """Return True iff ``annotation`` contains a ``TypeVar`` anywhere in its shape.

    Walks parameterised generics (``list[T]``, ``tuple[T, ...]``,
    ``dict[str, T]``, ``Embed[T]``, ``Annotated[T, ...]``, unions of
    these) and stops at the first ``TypeVar`` leaf. Depth-bounded so
    pathological recursive aliases don't loop forever.
    """
    if depth > 64:
        return False
    if isinstance(annotation, TypeVar):
        return True
    args = get_args(annotation)
    if not args:
        return False
    return any(
        a is not Ellipsis and _annotation_contains_typevar(a, depth + 1) for a in args
    )


def read_class_annotations(cls: type) -> dict[str, type | TypeVar | ForwardRef]:
    """Read a class's annotations through ``annotationlib``, robustly.

    Parameters
    ----------
    cls
        The class whose annotations to read.

    Returns
    -------
    dict
        Mapping of attribute name to resolved annotation. Forward
        references resolve to ``ForwardRef`` proxies rather than raising
        ``NameError``; the caller resolves them lazily.

    Notes
    -----
    The strategy is two-pass to handle both modern PEP 649 annotations
    and legacy modules that still use ``from __future__ import annotations``
    (which stores annotations as raw strings, bypassing ``__annotate__``):

    1. Call ``annotationlib.get_annotations(cls, format=FORWARDREF)``.
       For PEP 649 deferred annotations this returns evaluated types.
    2. Any entries that come back as ``str`` (legacy stringified
       annotations) are evaluated against the class's module globals. On
       NameError we wrap in ``ForwardRef`` so mutual-recursive references
       can be closed later.

    didactic never reads ``cls.__annotations__`` directly.
    """
    raw = annotationlib.get_annotations(
        cls,
        format=annotationlib.Format.FORWARDREF,
    )

    # If everything is already evaluated, we're done.
    if not any(isinstance(v, str) for v in raw.values()):
        return raw

    # Legacy stringified annotations: resolve against the module globals
    # plus a localns that includes the class itself (for self-reference).
    module = sys.modules.get(cls.__module__)
    globalns: dict[str, Opaque] = getattr(module, "__dict__", {}) or {}
    localns: dict[str, Opaque] = dict(vars(cls))
    localns.setdefault(cls.__name__, cls)

    resolved: dict[str, type | TypeVar | ForwardRef] = {}
    for name, ann in raw.items():
        if isinstance(ann, str):
            try:
                resolved[name] = eval(ann, globalns, localns)
            except NameError:
                resolved[name] = ForwardRef(ann)
        else:
            resolved[name] = ann
    return resolved


def _build_field_spec(
    name: str,
    annotation: type | TypeVar | ForwardRef,
    raw_default: DefaultOrMissing | Field,
) -> FieldSpec:
    """Resolve one annotation into a FieldSpec.

    Parameters
    ----------
    name
        The Python attribute name.
    annotation
        The (resolved) type annotation.
    raw_default
        Either a [Field][didactic.api.Field] descriptor, ``MISSING``, or a
        plain default value.

    Returns
    -------
    FieldSpec
        The resolved field record.

    Raises
    ------
    didactic.types._types.TypeNotSupportedError
        If the annotation is not (yet) translatable.
    """
    # generic-parameter annotations (TypeVar instances introduced by
    # PEP 695 ``class Foo[T]:`` syntax) are deferred. The class is
    # "abstract" until a concrete subclass binds them. We record the
    # name on __field_specs__ but produce no translation yet; the field
    # cannot be set or read until the class is parameterised.
    # generic-parameter annotations land as either a TypeVar instance
    # (when annotations are evaluated at class-creation time) or as a
    # ForwardRef wrapping the type-variable's name (when
    # ``from __future__ import annotations`` defers evaluation). Both
    # paths produce a deferred FieldSpec.
    tv_name: str | None = None
    if isinstance(annotation, TypeVar):
        tv_name = annotation.__name__
    elif (
        isinstance(annotation, ForwardRef)
        and len(annotation.__forward_arg__) == 1
        and annotation.__forward_arg__.isidentifier()
        and annotation.__forward_arg__.isupper()
    ):
        tv_name = annotation.__forward_arg__
    elif _annotation_contains_typevar(annotation):
        # Nested TypeVar (e.g. ``items: tuple[T, ...]`` or
        # ``by_name: dict[str, T]``). Defer the same way as a bare
        # TypeVar; ``Model.__class_getitem__`` substitutes through
        # the nested shape on parameterisation.
        tv_name = "<nested>"
    if tv_name is not None:
        from didactic.types._types import TypeTranslation  # noqa: PLC0415

        deferred = TypeTranslation(
            sort=f"_TypeVar:{tv_name}",
            encode=_deferred_encode,
            decode=_deferred_decode,
            inner_kind="generic",
            from_json=_deferred_from_json,
        )
        # If the user supplied ``f: T = dx.field(default=..., description=...)``
        # the Field descriptor's metadata must survive on the deferred spec
        # so a parameterised subclass can propagate the default and metadata
        # onto its own (concrete-annotation) FieldSpec. Plain values land in
        # ``default`` directly.
        if isinstance(raw_default, Field):
            return FieldSpec(
                name=name,
                annotation=annotation,
                translation=deferred,
                default=raw_default.default,
                default_factory=raw_default.default_factory,
                converter=raw_default.converter,
                alias=raw_default.alias,
                description=raw_default.description,
                examples=raw_default.examples,
                deprecated=raw_default.deprecated,
                nominal=raw_default.nominal,
                usage_mode=raw_default.usage_mode,
                extras=dict(raw_default.extras) if raw_default.extras else {},
            )
        return FieldSpec(
            name=name,
            annotation=annotation,
            translation=deferred,
            default=raw_default,
            usage_mode="readwrite",
        )
    # Above branches return for ``TypeVar`` / ``ForwardRef`` cases; the
    # remaining annotation is a real ``TypeForm`` (a class, ``UnionType``,
    # ``TypeAliasType``, ``GenericAlias``, or an ``Annotated`` form). Cast
    # to drop the residual ``TypeVar | ForwardRef`` arms from pyright's
    # view.
    type_form = cast("TypeForm", annotation)

    # ``dx.field(opaque=True)`` short-circuits the type-classification
    # path: the annotation is read for documentation, but the value is
    # stored by-reference on the instance and never round-trips through
    # the encoded storage. Use ``make_opaque_translation`` so the FieldSpec
    # has a translation object the rest of the pipeline can pattern-match
    # without a None check; the encode/decode never actually run because
    # ``Model.__init__`` skips them for opaque fields.
    if isinstance(raw_default, Field) and raw_default.opaque:
        f = raw_default
        return FieldSpec(
            name=name,
            annotation=annotation,
            translation=make_opaque_translation(),
            default=f.default,
            default_factory=f.default_factory,
            converter=f.converter,
            alias=f.alias,
            description=f.description,
            examples=f.examples,
            deprecated=f.deprecated,
            nominal=f.nominal,
            usage_mode=f.usage_mode,
            extras=dict(f.extras) if f.extras else {},
            is_opaque=True,
        )

    translation = classify(type_form)
    annotated_meta = read_annotated_metadata(type_form)

    # default & metadata sourced from a Field instance, if present
    if isinstance(raw_default, Field):
        f = raw_default
        if f.constraint is not None and annotated_meta.axioms:
            # gentle warning would go here once we wire up logging;
            # for v0.0.1, the union behaviour is to combine both sources
            pass

        return FieldSpec(
            name=name,
            annotation=annotation,
            translation=translation,
            default=f.default,
            default_factory=f.default_factory,
            converter=f.converter,
            alias=f.alias,
            description=f.description or annotated_meta.description,
            examples=f.examples,
            deprecated=f.deprecated,
            nominal=f.nominal,
            usage_mode=f.usage_mode,
            axioms=annotated_meta.axioms,
            extras=dict(annotated_meta.extras) | (dict(f.extras) if f.extras else {}),
        )

    # plain default (possibly MISSING)
    return FieldSpec(
        name=name,
        annotation=annotation,
        translation=translation,
        default=raw_default,
        description=annotated_meta.description,
        axioms=annotated_meta.axioms,
        extras=dict(annotated_meta.extras),
    )


@dataclass_transform(
    eq_default=True,
    order_default=False,
    kw_only_default=True,
    frozen_default=True,
    field_specifiers=(Field, field),
)
class ModelMeta(type):
    """Metaclass for [Model][didactic.api.Model].

    Walks the class body's annotations + defaults at class-creation time
    and produces a per-class ``__field_specs__`` mapping. The full
    Theory-derivation pipeline (constraints, edges, axioms, colimits)
    drops in here in subsequent phases.

    Notes
    -----
    Subclasses inherit field specs through MRO walk in
    [collect_field_specs][didactic.models._meta.ModelMeta.collect_field_specs];
    explicit shadowing in a derived class replaces the inherited spec.

    See Also
    --------
    didactic.Model : the user-facing base class produced by this metaclass.
    """

    # populated on each subclass; read-only at runtime
    __field_specs__: dict[str, FieldSpec]
    __nested_forms__: dict[str, NestedForm]
    __field_readers__: dict[str, FieldReader]
    __schema_kind__: str
    __model_config__: ModelConfig
    __computed_fields__: tuple[str, ...]
    __derived_field_names__: tuple[str, ...]
    __class_axioms__: tuple[Axiom, ...]
    __field_validators__: dict[str, tuple[tuple[str, str], ...]]
    __model_validators__: tuple[str, ...]
    __theory_cache__: panproto.Theory | None

    @property
    def __theory__(cls) -> panproto.Theory:
        """The lazily-built ``panproto.Theory`` for this Model class.

        Returns
        -------
        panproto.Theory
            Materialised on first access by
            [build_theory][didactic.theory._theory.build_theory]; cached
            thereafter. Subsequent accesses return the same object.
        """
        cached = cls.__dict__.get("__theory_cache__")
        if cached is None:
            from didactic.theory._theory import build_theory  # noqa: PLC0415

            cached = build_theory(cast("type[Model]", cls))
            cls.__theory_cache__ = cached
        return cached

    # config keys we accept on the class header.
    # e.g. ``class Foo(dx.Model, extra="forbid"): ...``
    _CONFIG_HEADER_KEYS: frozenset[str] = frozenset(
        {"extra", "strict", "populate_by_name", "title", "description"}
    )

    def __new__(
        mcs,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Opaque],
        /,
        **kwargs: Opaque,
    ) -> ModelMeta:
        """Create the class and populate didactic-side metadata."""
        # split kwargs into config-overrides and pass-throughs
        config_overrides = {
            k: kwargs.pop(k) for k in list(kwargs) if k in mcs._CONFIG_HEADER_KEYS
        }
        cls = super().__new__(mcs, name, bases, namespace, **kwargs)

        # the very first pass over `Model` itself has nothing to extract
        if not bases or all(not isinstance(b, ModelMeta) for b in bases):
            cls.__field_specs__ = {}
            cls.__nested_forms__ = {}
            cls.__field_readers__ = {}
            cls.__schema_kind__ = name
            cls.__model_config__ = DEFAULT_CONFIG
            cls.__computed_fields__ = ()
            cls.__derived_field_names__ = ()
            cls.__class_axioms__ = ()
            cls.__field_validators__ = {}
            cls.__model_validators__ = ()
            return cls

        cls.__schema_kind__ = name
        cls.__model_config__ = mcs._resolve_config(cls, config_overrides)
        cls.__field_specs__ = ModelMeta.collect_field_specs(cls)
        # the fields that hold Models, which a Model stores as nodes
        cls.__nested_forms__ = {
            fname: spec.translation.nested
            for fname, spec in cls.__field_specs__.items()
            if spec.translation.nested is not None
        }
        # what attribute access needs of each spec, in one lookup
        cls.__field_readers__ = {
            fname: (
                None if spec.is_opaque else spec.translation.decode,
                spec.translation.nested,
            )
            for fname, spec in cls.__field_specs__.items()
        }
        cls.__computed_fields__ = computed_field_names(cls)
        # ``derived_field_names`` is a pure function of the class (it walks
        # the MRO for ``@derived``-marked properties), so materialise it once
        # here rather than recomputing it on every ``Model.__init__`` and
        # every ``model_dump``.
        cls.__derived_field_names__ = derived_field_names(cls)
        cls.__class_axioms__ = collect_class_axioms(cls)
        cls.__field_validators__ = ModelMeta.collect_field_validators(cls)
        cls.__model_validators__ = ModelMeta.collect_model_validators(cls)
        # placeholder for the cached panproto.Theory; populated lazily
        # by the `__theory__` property the metaclass exposes below.
        cls.__theory_cache__ = None

        from didactic.gadt._indexed import (  # noqa: PLC0415
            validate_model_index_declarations,
        )

        validate_model_index_declarations(cast("type[Model]", cls))

        # Strip field defaults from the class dict. Class attributes
        # shadow ``__getattr__`` during normal lookup, so leaving the
        # defaults in place would cause ``instance.field_name`` to return
        # the class-level default rather than the per-instance value.
        # AttributeError on delattr means the default lives on a base
        # class; our metaclass will already have stripped it when the
        # base was processed, so suppression is safe.
        for fname in cls.__field_specs__:
            if fname in cls.__dict__ and not callable(cls.__dict__[fname]):
                with contextlib.suppress(AttributeError):
                    delattr(cls, fname)

        return cls

    @staticmethod
    def _resolve_config(
        target: type, header_overrides: Mapping[str, Opaque]
    ) -> ModelConfig:
        """Pick the ModelConfig for a class.

        Parameters
        ----------
        target
            The class being created.
        header_overrides
            Keyword arguments from ``class Foo(dx.Model, extra="forbid")``-style
            class headers, scoped to known config keys.

        Returns
        -------
        ModelConfig
            The merged config. Header overrides take precedence over an
            explicit ``__model_config__`` attribute, which in turn takes
            precedence over inherited / default config.

        Raises
        ------
        TypeError
            If ``__model_config__`` is set but is not a
            [ModelConfig][didactic.api.ModelConfig].
        """
        explicit = target.__dict__.get("__model_config__")
        if explicit is None:
            # walk bases for an inherited config
            for base in target.__mro__[1:]:
                explicit = getattr(base, "__model_config__", None)
                if explicit is not None and explicit is not DEFAULT_CONFIG:
                    break
            if explicit is None:
                explicit = DEFAULT_CONFIG

        if not isinstance(explicit, ModelConfig):
            msg = (
                f"{target.__name__}.__model_config__ must be a ModelConfig "
                f"instance, got {type(explicit).__name__}"
            )
            raise TypeError(msg)

        if not header_overrides:
            return explicit

        # apply overrides via dataclasses.replace-shaped construction. The
        # ``header_overrides`` mapping is keyed on a known small set
        # (``_CONFIG_HEADER_KEYS``); each value is taken at face value and
        # validated by ``ModelConfig.__post_init__`` rather than statically.
        def _pick(key: str, fallback: Opaque) -> Opaque:
            return header_overrides.get(key, fallback)

        return ModelConfig(
            extra=cast("ExtraPolicy", _pick("extra", explicit.extra)),
            strict=cast("bool", _pick("strict", explicit.strict)),
            populate_by_name=cast(
                "bool", _pick("populate_by_name", explicit.populate_by_name)
            ),
            title=cast("str | None", _pick("title", explicit.title)),
            description=cast("str | None", _pick("description", explicit.description)),
        )

    @staticmethod
    def collect_field_specs(target: type) -> dict[str, FieldSpec]:
        """Walk MRO and produce the FieldSpec mapping for ``target``.

        Parameters
        ----------
        target
            The class to inspect.

        Returns
        -------
        dict
            Ordered mapping of field name to [FieldSpec][didactic.api.FieldSpec].
            Iteration order is "base classes first, then derived; within a
            class, definition order from the annotation table".

        Notes
        -----
        Implemented as ``@staticmethod`` rather than ``@classmethod`` because
        the metaclass itself is not used; we walk ``target.__mro__`` directly.
        The first argument is named ``target`` to avoid the ``cls``/``mcs``
        ambiguity that would arise on a classmethod of a metaclass.
        """
        seen: dict[str, FieldSpec] = {}

        # walk MRO in reverse so derived classes overwrite base entries.
        # For ancestor classes the FieldSpec is already finalised
        # (defaults captured during their own construction); copy the
        # spec verbatim. For ``target`` itself we re-run
        # ``_build_field_spec`` because the raw default still lives on
        # the class dict and hasn't been stripped yet. Reading
        # ``__dict__`` for ancestor classes would surface no default,
        # because the metaclass strips field defaults from the class
        # dict at the end of each Model's class-creation step.
        for klass in reversed(target.__mro__):
            if not isinstance(klass, ModelMeta):
                continue
            if klass is target:
                anns = read_class_annotations(klass)
                for fname, ann in anns.items():
                    if fname.startswith("_"):
                        continue
                    raw_default = klass.__dict__.get(fname, MISSING)
                    seen[fname] = _build_field_spec(fname, ann, raw_default)
            else:
                ancestor_specs = getattr(klass, "__field_specs__", None)
                if ancestor_specs is None:
                    continue
                for fname, spec in ancestor_specs.items():
                    if fname.startswith("_"):
                        continue
                    seen[fname] = spec

        return seen

    @staticmethod
    def collect_field_validators(
        target: type,
    ) -> dict[str, tuple[tuple[str, str], ...]]:
        """Walk MRO and collect ``@validates``-tagged methods.

        Parameters
        ----------
        target
            The class to inspect.

        Returns
        -------
        dict
            Mapping ``field_name -> tuple of (method_name, mode)`` in
            registration order. Methods are stored by name (not bound
            callable) so that subclasses overriding a validator method
            transparently take effect: ``getattr(cls, method_name)`` at
            call time picks up the override via normal MRO.

        Notes
        -----
        Walks ``target.__mro__`` in reverse so subclass declarations
        override ancestor declarations. A subclass method that shadows
        an ancestor validator *without* re-applying ``@validates``
        unregisters that method's marker; the override is taken at face
        value.
        """
        # method_name -> marker dict, populated in reverse-MRO order so
        # the subclass entry wins. Subclass methods that shadow without
        # the marker remove the ancestor entry.
        markers: dict[str, dict[str, Opaque]] = {}
        for klass in reversed(target.__mro__):
            if not isinstance(klass, ModelMeta):
                continue
            for member_name, member in vars(klass).items():
                if member_name.startswith("__"):
                    continue
                marker = getattr(member, "__didactic_validator__", None)
                if marker is None:
                    func = getattr(member, "__func__", None)
                    if func is not None:
                        marker = getattr(func, "__didactic_validator__", None)
                if marker is not None:
                    markers[member_name] = cast("dict[str, Opaque]", marker)
                elif callable(member) and member_name in markers:
                    # subclass shadows the ancestor validator without
                    # re-tagging; honour the override and drop the marker
                    del markers[member_name]

        # invert to per-field tuples, preserving registration order
        per_field: dict[str, list[tuple[str, str]]] = {}
        for member_name, marker in markers.items():
            field_names = cast("tuple[str, ...]", marker["fields"])
            mode = cast("str", marker["mode"])
            for fname in field_names:
                per_field.setdefault(fname, []).append((member_name, mode))
        return {fname: tuple(items) for fname, items in per_field.items()}

    @staticmethod
    def collect_model_validators(target: type) -> tuple[str, ...]:
        """Walk MRO and collect ``@model_validator``-tagged methods.

        Returns
        -------
        tuple of str
            Method names, in MRO-then-declaration order. Methods are
            stored by name (not bound callable) so a subclass override
            takes effect through normal MRO at call time. A subclass
            method that shadows a tagged ancestor *without* re-applying
            ``@model_validator`` removes the ancestor's marker, matching
            the per-field validator collection's policy.
        """
        markers: dict[str, dict[str, Opaque]] = {}
        for klass in reversed(target.__mro__):
            if not isinstance(klass, ModelMeta):
                continue
            for member_name, member in vars(klass).items():
                if member_name.startswith("__"):
                    continue
                marker = getattr(member, "__didactic_model_validator__", None)
                if marker is None:
                    func = getattr(member, "__func__", None)
                    if func is not None:
                        marker = getattr(func, "__didactic_model_validator__", None)
                if marker is not None:
                    markers[member_name] = cast("dict[str, Opaque]", marker)
                elif callable(member) and member_name in markers:
                    del markers[member_name]
        return tuple(markers)


__all__ = [
    "ModelMeta",
]
