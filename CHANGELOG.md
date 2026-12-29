# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.18.4] - 2026-12-28

### Changed

- The stored text of a Model whose embedded Models hold Models themselves is
  different. `to_storage_dict`, pickles, and `TypeAdapter.dump_json` write it;
  `model_dump` and `model_dump_json` do not and are unchanged. Storage dicts
  and pickles written by 0.18.3 are read to equal Models, whatever the types of
  their fields. 0.18.3 cannot read the new text and raises `TypeError` on the
  affected fields. `from_storage_dict` now refuses malformed stored text in a
  field that holds Models with a `ValidationError` located at the field; it
  accepted it, and reading the field raised. ([#95])

### Fixed

- The stored text of a field that holds plain Models (`M`, `Embed[M]`,
  `M | None`, `tuple[M, ...]`, `dict[str, M]`, `frozenset[M]`, and nestings of
  these) is now linear in the size of the tree. Every level escaped the levels
  below it again, so the text of a Model that holds its own kind was
  exponential in its depth: a chain nested through a `tuple[M, ...]` field took
  1,625 characters at depth 4 and 393,397 at depth 8, and takes 145 and 285
  now. ([#95])
- Building a Model around others, walking down it, dumping it, comparing it,
  hashing it, and pickling it take time linear in the size of the tree for the
  same fields. A Model now shares the storage of the Models it embeds and
  prints it only for a pickle or a storage dict, so reading an embedded Model
  parses nothing (after unpickling, nothing after the first read) and is about
  three times as fast. Dumping a `frozenset` of several Models still orders
  its members by their `repr`, as before. ([#95])

[#95]: https://github.com/panproto/didactic/issues/95

## [0.18.3] - 2026-11-25

### Changed

- `didactic` requires `panproto>=0.78.0`. ([#93])

### Fixed

- A Model's Theory declares the sort of every other Model it names: the target
  of a `Ref`, `Embed` or Model-typed field, and the Models a tagged union or a
  recursive alias constructs from. Panproto 0.77 rejects a Theory that leaves
  one undeclared. `build_theory_spec` and structural fingerprints are
  unchanged. ([#93])
- The Theory of a Model with several Model parents is the pushout of their
  fields as fields of the Model, so inherited accessors take the Model's own
  sort. They kept the parents' sorts before, and panproto 0.77 rejects that
  join. Unrelated parents that declare a field at the same type now join.
- A Model's records can be staged in a `Repository` under panproto 0.78: the
  constraint sorts of the Model's schema are annotations, and a field holds its
  JSON value whole, nested Models included.

[#93]: https://github.com/panproto/didactic/issues/93

## [0.18.2] - 2026-11-11

### Fixed

- Building, reading, and dumping tagged-union values held in container fields
  (`tuple[U, ...]`, `U | None`, `dict[str, U]`, `frozenset[U]`, nestings of
  these, and Models holding them) now take time linear in the size of the
  tree. A chain nested `d` levels deep through a `tuple[U, ...]` field cost
  about `2 ** (d + 1)` Model constructions to build, to read down, or to dump;
  building it now constructs only the caller's Models, and reading or dumping
  it constructs none. A stored union value is read back exactly as it was
  validated, so an `after` validator that is not idempotent is no longer
  applied a second time when the value is read from a union-typed field or
  dumped from inside a container. `model_dump`, `model_dump_json`, stored
  values, and validation errors are otherwise unchanged. ([#91])

[#91]: https://github.com/panproto/didactic/issues/91

## [0.18.1] - 2026-10-30

### Fixed

- A validation failure inside a `dict[str, T]` or `tuple[T, ...]` field of
  Models or tagged unions now carries the element's dict key or list index in
  `ValidationErrorEntry.loc`, at every depth and on both the `model_validate`
  and `model_validate_json` paths, so a bad `dev` entry of a `datasets` map
  reports `("datasets", "dev", "corruption")` instead of
  `("datasets", "corruption")`. ([#88])
- `didactic-settings` composition accepts a tagged-union root as the schema:
  the document's discriminator selects the variant exactly as it does at a
  union-typed field, and a document with no tag is refused at settle with the
  registered tags instead of rejecting the discriminator as an unknown key.
  ([#89])

[#88]: https://github.com/panproto/didactic/issues/88
[#89]: https://github.com/panproto/didactic/issues/89

## [0.18.0] - 2026-10-16

### Added

- `didactic-settings` supports explicit list accumulation across composition
  layers: `field+` appends and `+field` prepends in documents and dotted
  overrides. Extensions retain schema checks, tagged-union descent,
  interpolation, precedence order, schema defaults for unset lists, and
  per-element provenance; a later wholesale write still replaces the list.
  Selected fragments may now inherit sibling fragments through their own
  cycle-checked `defaults` list. ([#85])

[#85]: https://github.com/panproto/didactic/issues/85

## [0.17.6] - 2026-10-11

### Added

- `Repository.decoded_data_at(ref)` returns typed
  `DecodedCommittedDataset` values with ordinary JSON-like records while
  retaining each committed dataset's key, schema id, record count, and order.
  History traversal accepts branches, tags, full commit ids, and commit-id
  prefixes without changing HEAD or staged state; the raw canonical bytes from
  `Repository.data_at(ref)` remain available. ([#83])

[#83]: https://github.com/panproto/didactic/issues/83

## [0.17.5] - 2026-10-09

### Added

- `Repository.add_data(..., schema_id=...)` can validate and commit a dataset
  against an exact persisted Panproto schema without changing HEAD or the
  staged schema. The wrapper also exposes Panproto's `skip_verify` option.

## [0.17.4] - 2026-10-09

### Fixed

- Resolver arguments now preserve a backslash before characters without
  interpolation syntax instead of silently deleting it. Escapes for commas,
  closing braces, backslashes, quotes, brackets, braces, and `${` retain their
  literal behavior across direct resolution, traced resolution, and settings
  composition. ([#79])

[#79]: https://github.com/panproto/didactic/issues/79

## [0.17.3] - 2026-10-09

### Added

- Model schemas now contain a deterministic vertex for every declared field,
  with the field's didactic sort, structural kind, requiredness, usage mode,
  axioms, serialized name, and nominal or structural identity. Scalar,
  reference, embedded, and tagged-union fields can thus be addressed
  independently by panproto VCS operations.
- `Repository.blame_field()` exposes first-parent field attribution as a typed
  `Blame` record. Attribution follows a field through committed schema
  migrations, including field renames, using panproto 0.75.0's migration-aware
  vertex blame.

### Fixed

- `Repository.add(Model)` no longer erases field structure or
  `FieldSpec.nominal`. Same-named Models with different field shapes now commit
  different schemas, while Model data staging, replay, schema validation, and
  codec round trips continue to use the field-addressable representation.
  ([#75])

[#75]: https://github.com/panproto/didactic/issues/75

## [0.17.2] - 2026-10-08

### Fixed

- Interpolation cycle diagnostics now report the complete closed reference
  path in deterministic evaluation order, such as `a -> b -> c -> a`.
  `InterpolationError.cycle_path` exposes the same path structurally, while
  `InterpolationError.path` remains the leaf whose evaluation exposed the
  cycle. ([#74])

[#74]: https://github.com/panproto/didactic/issues/74

## [0.17.1] - 2026-09-16

### Fixed

- A `str | None` field given the text `"null"` read back as `None`. The
  optional wire form spells `None` as the text `null`, and a present
  string with that exact encoding collided with it; lairs' `Token.text`
  lost any token spelt `null`, which Hypothesis found in bead's layers
  round-trip law. A present value whose encoding is `null` followed by
  any run of backslashes now gains one backslash on the wire and loses it
  on read, so `None` and every string stay distinct for any inner type.
  No other value changes its stored or pickled form.

## [0.17.0] - 2026-09-16

### Added

- `didactic-settings` ships the configuration composition engine ported
  from bead's `bead.config.compose`. `didactic.settings.compose(path,
  schema=...)` composes a validated model from a primary file and the
  fragments its `defaults:` list selects, a `base` mapping, a profile
  (a name under `profiles/` or a mapping), overlay files or mappings, and
  dotted overrides, in that precedence; `compose_traced` returns the
  value with the merged tree, the record and the ladder of `Layer`
  records as a `Composed`; `compose_layers` runs the engine over a ladder
  a caller assembled; `strict_merge` merges one mapping over another
  under a schema. JSON joins TOML as a format read through the standard
  library, everywhere the engine reads a file.
- Union descent. A tagged-union field is descended rather than treated
  as an opaque leaf: the discriminator is read before any sibling key,
  the node's keys are checked against the selected variant's fields, and
  a key belonging to another variant is refused naming both variants and
  the layer that selected the one in force. A node no layer has tagged
  merges provisionally and the settle pass, after the last layer,
  injects the tag of the variant the field default is an instance of, so
  `{momentum: 0.5}` then `{kind: sgd}` and the reverse compose to the
  same tree. A later explicit tag switches the variant and drops the old
  variant's private fields. Unions nest inside variants, `dict[str, T]`
  entries and `tuple[T, ...]` elements; textual tags are decoded against
  each variant's literal, so an integer-tagged union is selected from
  the environment; a discriminator must be a literal, never an
  interpolation.
- Config groups. Rooted at each search root (the primary file's parent,
  then `search_path`), a group is a directory named by the slot's dotted
  path with `.` as `/`, and a fragment is one document in it holding the
  slot's value. Three spellings feed one ordered selection table keyed by
  slot: a one-key `{slot: name}` entry in the primary file's `defaults:`
  list (Hydra's slash spelling is accepted; `null` records no selection),
  the `groups=` mapping (`None` deselects), and override strings whose
  key contains `/`. The table merges above `base` and below the file
  body. A missing fragment is `MissingFragmentError` listing every path
  tried and the names available.
- Per-leaf provenance. Every leaf of the composed model carries an
  `Origin` record (`kind`, `name`, `path`, `expression`, `label`), and
  `Provenance` is an immutable sorted mapping from dotted leaf path to
  origin with `paths`, `source_of`, `under`, `by_layer` and `to_dict`.
  The record covers exactly the leaves of `model_dump_json()`: partial
  overlays keep per-leaf attribution, subtree overwrites prune, leaves no
  layer wrote are `default`, and an interpolated leaf keeps its layer and
  gains the expression. The instance carries it as `__provenance__` and
  `provenance_of(instance)` reads it back. A list is one leaf, so the
  record stops at the list boundary.
- Interpolation with a resolver registry: OmegaConf's grammar (absolute
  and relative references, list indexing, nesting, concatenation,
  resolver calls, escapes) resolved once over the settled tree, with
  `register_resolver`, `unregister_resolver`, `list_resolvers`,
  `active_root`, a per-call `resolvers=` overlay, `resolve_traced`, and
  `lookup(path)`, which evaluates a path inside the active evaluation so
  a cycle through a resolver is reported as a cycle. The built-in set is
  `oc.env`, `oc.select`, `oc.decode`, `oc.deprecated`, `oc.create`,
  `oc.dict.keys` and `oc.dict.values`. Field defaults may carry `${...}`
  expressions; they are materialised before interpolation and resolve
  against the composed tree.
- `Settings.load(path, *, profile, groups, overlays, overrides,
  search_path, resolvers, **values)` composes the primary file, its
  groups, the profile, the overlays, the declared sources and the
  overrides through the same engine; `Settings.load_traced` returns the
  `Composed` record; `__search_path__` names directories holding
  fragments and profiles. `Source` is a public base class implementing
  `layer(schema)`. `EnvSource` and `DotEnvSource` read nested paths
  (`APP_TRAINER__EPOCHS`), whole model, union and map slots as JSON
  object text, and map entries below a map slot; `DotEnvSource` accepts
  `export KEY=value`; `FileSource` takes `required=`; `CliSource` takes
  dotted and `__`-joined keys. Text from every textual layer is decoded
  by the leaf's annotation (`str`, `bool`, `int`, `float`, `Literal`,
  `Enum`, `T | None`, `Annotated`, `tuple`, `frozenset`, JSON for slots).
- Structured errors: `ConfigError` carries `path`; `UnknownKeyError`
  (`allowed`, `declared_by`, `set_by`), `UnknownVariantError` (`value`,
  `registered`), `MissingFragmentError` (`group`, `name`, `tried`,
  `available`), `CoercionError` (`expected`, `text`) and
  `OverrideSyntaxError`; `InterpolationError` carries the path of the
  leaf being resolved.
- `didactic.types.unwrap_annotated` is exported publicly.
- Hygiene tests pin that composing from TOML imports neither `panproto`
  nor `yaml` (nor `torch` or `transformers`), that composing from YAML
  adds `yaml` only, that no engine module imports a forbidden name, and
  that opening a YAML file without PyYAML names the
  `didactic-settings[yaml]` extra.
- bead's compose test suite is carried as the conformance spec under
  `packages/didactic-settings/tests/conformance/`, with three textual
  rewrites (`from bead.config.compose import` to
  `from didactic.settings import`, `profile_dict=` to `base=`,
  `extra=[overlay]` to `overlays=[overlay]`) plus two annotations on a
  `root` dict and named resolver functions in place of lambdas so the
  files pass strict pyright; no assertion changes.

### Changed

- A scalar field given a value of the wrong Python type (`"5"` or `2.0`
  or `True` for `int`, `1` for `bool`, a number for `str`, and the
  `bytes`, `Decimal`, `datetime`, `date`, `time` and `UUID` adapters
  alike) is refused as a `ValidationError` entry of type `type_error`
  with the field's `loc` and the message `expected int, got str`. The
  adapters raised `AssertionError` before, which carried no location and
  vanished under `python -O`.
- A validation failure inside a nested model, a tagged-union variant or
  a container of either is reported by the outer model: each inner entry
  is re-located under the field name (`loc == ("trainer", "mode")`),
  `ValidationError.model` is the outer class, and the outer model keeps
  collecting its other fields' errors instead of stopping at the first
  nested failure. Code matching `error.model is Inner` reads the
  location from `loc` instead.
- `Settings.__provenance__` is a `Provenance` of `Origin` records keyed
  by dotted leaf path, not a `dict[str, str]` keyed by top-level field.
  Code that compared `__provenance__["port"] == "env"` reads
  `__provenance__["port"].label == "source:env"` (or `.kind ==
  "source"` and `.name == "env"`); a default is labelled `default` and a
  keyword override `override:port=9999`.
- `FileSource` no longer drops unknown top-level keys silently; a key the
  schema does not declare, at any depth, is refused as
  `UnknownKeyError` with its dotted path and `(set by source:file)`.
- `Settings` sources implement `Source.layer(schema)` returning a
  `Layer`, replacing the private `fetch`; `separator`, `name` and
  `required` are keyword-only. Sources sit above the profile and
  overlays and below the overrides. `Settings.load(**values)` keys are
  dotted paths with `__` as the separator and are typed overrides.
- `Settings.__init_subclass__` refuses a field named after one of
  `load`'s keywords (`path`, `profile`, `groups`, `overlays`,
  `overrides`, `search_path`, `resolvers`) and two sources sharing a
  name, both with `TypeError` at class creation.
- Environment, dotenv and CLI text is decoded by the full leaf
  annotation rather than coerced for `int`, `float` and `bool` only, and
  unreadable text is `CoercionError` rather than a validation failure.
- A value that arrives typed (a file, a `base` or overlay mapping, a
  `(key, value)` pair, `Settings.load(**values)`, a typed CLI argument, a
  resolver result) is checked against the leaf annotation when it is
  written, so a wrong-typed leaf is `CoercionError` with the leaf's path
  and the layer that set it (`bool` never satisfies `int`, `int`
  satisfies `float`, a `Literal` or `Enum` needs a member of the same
  type, a `Path`, `datetime`, `date`, `time`, `UUID`, `Decimal` or
  `bytes` leaf takes its JSON text form). Every element of a
  `tuple[Model, ...]` or `tuple[Union, ...]` list is checked, so a
  non-mapping element is refused as `items[0]`. The resolved tree is
  validated through `model_validate_json`, so `Path` and `datetime`
  leaves compose from every layer. `None` at an optional list slot
  (`tuple[int, ...] | None`) is accepted from every layer, typed or
  textual, and refused at a required one as `ConfigError`.
- Text holding a `${...}` expression is kept as it is from a textual
  layer whatever the leaf annotation, and an expression may sit at a
  leaf, a list, a map or a model slot in any layer; the resolved value is
  checked against the schema, and text a resolver produced at a
  non-`str` leaf is decoded by the annotation, so
  `trainer.epochs=${oc.env:EPOCHS}`, `LOFI_T__N='${seed}'` and
  `tags: ${oc.dict.keys:paths}` compose. A union slot still needs a
  literal tag at merge time. A textual `null`, `~` or empty value clears
  an optional model, union or map slot.
- The schema's default map is the lowest layer of a `dict[str, T]` slot:
  a default entry survives a layer that adds another key, and a layer's
  entry composes over the default entry of the same key, through a
  default union entry's tag included.
- A computed or derived field name is accepted and dropped from document
  layers only (a file, a mapping, a profile, an overlay, a file source);
  in an override, a `Settings.load(**values)` keyword or a textual source
  it is refused as `UnknownKeyError` saying the field is computed.
- A typed discriminator must match a variant's literal by type as well
  as value (`True` does not select `Literal[1]`, `1` does not select
  `Literal[True]`); `UnknownVariantError.registered` and
  `UnknownKeyError.declared_by` carry the live tag values rather than
  their text, messages render them with `repr` (`Stage registers:
  [1, 2]`), and a variant registered under several literals is named
  once, by its first. A discriminator given under an alias the variants
  declare selects the variant. Before any tag is known, a root-declared
  field a variant shadows with another annotation or optionality is
  refused until the tag is set. An empty union node names the layer
  that created it in the `selects no variant` message.
- For code moving from `bead.config.compose`: `ComposeValue` is
  `ConfigValue`; `compose(profile_dict=...)` is `compose(base=...)` and
  `compose(extra=[...])` is `compose(overlays=[...])`; the primary
  file's `defaults:` entries and profiles are resolved against a search
  path rather than the file's directory alone. Scalar maps
  (`dict[str, str]`) merge key by key instead of being overwritten
  wholesale, and `dict[str, Model]` entries descend into their models
  and variants. Overrides and `base` documents are strict-checked at
  merge time, so an undeclared key is `ConfigError` with its dotted path
  rather than a validation error or nothing. Override values are read by
  the leaf annotation, falling back to a standard-library scalar grammar
  rather than YAML: `items=[a, b]` with bare words no longer parses
  (write `items='["a", "b"]'` or `items=a,b` under `tuple[str, ...]`),
  and `yes` and `no` are strings under `str`. Fields of a
  tagged-union variant, the discriminator included, are settable from
  every layer. `oc.select`, `oc.dict.keys`, `oc.dict.values`,
  `oc.deprecated` and `oc.create` are implemented in full (bead's
  raised or passed through); `oc.decode` keeps its base64 reading.
  Resolver arguments are split on commas outside brackets, braces and
  quotes, so `${oc.decode:[1, 2]}` passes one argument. A reference
  cycle through a resolver that reads the tree with `lookup` is reported
  as a cycle instead of overflowing the stack.

### Removed

- The empty `toml` extra of `didactic-settings`; TOML is read through
  `tomllib` and needs no extra.
- The string-valued `Settings.__provenance__` and the private
  `_Source.fetch` protocol.

## [0.16.0] - 2026-09-14

### Changed

- `dx.GADT` declarations take their telescopes as keyword arguments, in
  order, and express dependence between inputs as lambdas over earlier
  names. `lang.constructor("IntLit", value=El[int_code()], returns=Expr[int_code()])`
  replaces a tuple of `dx.param` calls, and
  `lang.eliminator("evaluate", t=Ty, expression=lambda t: Expr[t], returns=lambda t: El[t], body=...)`
  declares and defines an eliminator in one call. A family is applied to
  its indices by subscripting, `Expr[t]`, and `dx.Implicit(Nat)` marks an
  input Panproto infers. `Operation.define` takes a lambda over the
  eliminator's inputs. Every reference is a Python object, so a misspelt
  constructor or variable fails on the line that contains it rather than
  at `compile()`, and editors can complete and rename them.
- Case analysis is `dx.match(scrutinee, IntLit=lambda value: value, ...)`,
  one keyword per constructor with a lambda over that constructor's
  binders. Inside an eliminator body the constructor names are checked
  against the scrutinee's family and each branch's binder count against
  its constructor, with the valid set named on a miss. An operation may
  stand in for a lambda that would only apply it, so `nil=fallback` reads
  as `nil=lambda: fallback()`.
- `dx.let(bound, lambda x: body)` binds the lambda's parameter.
- The declaration surface is typed for a strict checker: lambdas are
  typed as unions over arities up to eight, so each binder is inferred as
  `dx.Var` rather than left unknown.
- `GADTDeclarationError` and `GADTReductionError` live in
  `didactic.gadt._errors`; their public import paths are unchanged.

### Removed

- `dx.var`, `dx.app`, `dx.branch`, `dx.case`, and `dx.param`. Variables
  are lambda parameters, applications are calls on the operation,
  branches and cases are `dx.match`, and parameters are keyword
  arguments. The term classes `Var`, `App`, `Branch`, `Case`, and `Let`
  remain exported for code that builds terms directly.

## [0.15.0] - 2026-09-12

### Added

- `dx.GADT` declares arbitrary first-order indexed families, constructors with
  refined result indices, dependent motives, user-defined eliminators,
  equations, and directed rewrites. Its immutable term AST covers variables,
  applications, holes, lets, and cases with capture-avoiding substitution and
  canonical JSON transport.
- `dx.Universe` and `dx.indexed_by` connect dependent families to `Model`
  fields. Construction, JSON validation, and immutable updates reject a
  payload whose type or symbolic sort does not match its stored indices.
- Indexed models emit dependent Model-sort telescopes and include their GADT
  declarations in the generated Panproto theory. JSON Schema, Pydantic, and
  FastAPI preserve known index cases as conditional schemas and cross-field
  validators.
- The GADT test suite covers dependent heterogeneous telescopes, index-refined
  case coverage, wrong and unreachable branches, branch-local skolem escape,
  morphism index preservation, colimits, serialization, capture avoidance,
  rewrite fuel, and property-based round trips.

### Changed

- panproto is now required at `>=0.74.2`. This preserves historical object
  identities across schema migrations and permits defining equations for
  eliminators whose family indices are inferred from explicit arguments.
- `Model.with_()` reconstructs through the normal validation path, so field
  validators, class axioms, and indexed invariants are rechecked atomically.
- Compatibility reports classify any changed indexed contract as breaking.
  Automatic migration synthesis now requires an explicit migration when a
  family's indices, cases, theory, or Python carriers change.
- Inbound Model synthesis fails closed on an indexed primary sort because a
  Panproto Theory does not retain the Python carrier annotations required to
  reconstruct `IndexedBy` validation.
- All four distributions and runtime version constants are now `0.15.0`.

## [0.14.0] - 2026-09-11

### Added

- `didactic.extensions` provides an exact-version, checked lowering boundary for
  external typed languages. A lowerer must check its source, lower it, and validate
  the target; Didactic does not erase or reinterpret extension semantics between
  those steps.
- `tools/qiec_interop.py` exercises the planned Quivers integration contract with
  indexed `Vec` and parameterized `State` fixtures, including Panproto transport and
  schema migration.

### Changed

- panproto is now required at `>=0.74.1`, which supplies index-aware case coverage
  and dependent case motives needed by the QIEC boundary.
- `CommittedDataset.data` is documented and tested as Panproto's validated canonical
  MessagePack encoding rather than the original input JSON text.

## [0.13.1] - 2026-09-09

### Changed

- panproto is now required at `>=0.72.1`, up from `>=0.72.0`, for
  `panproto.typecheck_theory`.

### Added

- **Every Theory didactic emits is typechecked in CI.**
  `panproto.create_theory` deserialises a spec and returns, so it accepts
  a theory whose declarations do not hang together; `typecheck_theory` is
  the check that does not. `test_theory_typechecks.py` runs it over one
  model per translation path: scalars, containers, optionals, `Ref` and
  `Embed` edges, bare Model fields, enums, tagged unions in every
  spelling, a variant-free union root, and a union variant. This is the
  gate the 0.13.0 defect needed and did not have. That defect shipped
  because nothing in didactic could reach the checker before panproto
  0.72.1, and the fix was verified against a local panproto build rather
  than in CI.

  Two tests keep the gate honest. One is a negative control: a theory
  closed against a constructor that does not exist must be rejected, so a
  checker that returned unconditionally cannot leave the file green. The
  other rebuilds the pre-0.13.0 shape from a real spec, putting the
  `Closed` closure back on a sum sort whose accessor outputs it, and
  asserts it is rejected for the reason the original was.

## [0.13.0] - 2026-09-08

### Fixed

- **A Theory carrying a union-typed field passes panproto's theory
  typechecker.** The sum sort a `dx.TaggedUnion` root or a Model-ref
  recursive alias contributes was declared `Closed` against its
  constructors. `Closed` says those constructors are the only ways to
  build a value of the sort, and panproto's `typecheck_theory` enforces
  it by rejecting any operation outside the list whose output is that
  sort. A union-typed field emits exactly such an operation: `parser` is
  an operation from `RunSpec` to `ParserSpec`, so it builds a
  `ParserSpec` too, and a match over the sort would not be exhaustive.
  Every Theory with a union-typed field therefore failed the check,
  which went unnoticed because `create_theory` does not typecheck and
  the checker was not reachable from Python before panproto 0.72.1. The
  sum sort is now `Open` and its arms travel in a `constructors` key,
  which is the list didactic itself consumes. The alternative, routing
  the field through an opaque value sort to keep `Closed`, would have
  cost the structural edge from the owner to the union that 0.12.0
  established, in exchange for an exhaustiveness guarantee nothing in
  didactic reads.

### Changed

- `didactic.synthesis` reads a sum sort's arms from the new
  `constructors` key, falling back to a `Closed` closure so a spec
  persisted by an earlier release still synthesises, and then to the ops
  table so a sum sort still resolves after a `panproto.Theory` round
  trip drops both didactic-private keys.
- The spec dict from `build_theory_spec` changes shape for every model
  carrying a `dx.TaggedUnion` or Model-ref-alias field, so those models'
  structural fingerprints change. Models without one are unaffected.
  Regenerate schema URIs and migration-registry entries for the
  affected models rather than hand-editing them.

## [0.12.0] - 2026-09-07

### Fixed

- **An optional field points at the sort it targets, rather than at a
  sort nothing declares.** `TypeTranslation.sort` is a didactic-side
  descriptor, not a bare sort name: the optional wrapper spells it
  `Maybe (Ref Target)`. The three edge branches of `build_theory_spec`
  read it as a name, so `p: Node | None` emitted an operation whose
  output was the string `Maybe Node`, and `p: Ref[Target] | None` one
  whose output was `Maybe (Ref Target)`, the `Ref ` prefix now being
  unreachable to the `removeprefix` that was meant to strip it. No
  theory declares those sorts, and none can: a panproto `SortExpr`
  applies a sort to dependent terms, so there is no `Maybe` former to
  apply to a sort. An edge now names the same sort its required
  counterpart does, and optionality is recorded as an `optional` key on
  the operation.
- **A sort contributed by an element type survives the container that
  wraps it.** The optional, tuple, frozenset and dict wrappers each
  built a fresh `TypeTranslation` and dropped whatever auxiliary sorts
  and ops the inner one carried, so a `TaggedUnion` behind
  `tuple[T, ...]` or `dict[str, V]` left its sum sort undeclared, and an
  optional union field named a target the Theory did not declare. The
  wrappers now carry that contribution through, which is what makes the
  edge above resolve. A container field's own sort is unchanged: its
  encoded form is a JSON string, so it keeps its `Val[Str]` constraint
  sort.

### Changed

- The spec dict from `build_theory_spec` changes shape for two families
  of field, so the structural fingerprint of a model carrying one
  changes with it: an optional `Ref[T]`, `Embed[T]` or `TaggedUnion`
  field, and a container over a `TaggedUnion`. Every other model
  fingerprints exactly as it did in 0.11.0, verified by comparing
  fingerprints across the two versions. A model in the affected families
  takes a new schema URI and a new migration-registry entry; regenerate
  those rather than hand-editing, and note that `docs/project/stability.md`
  lists the spec dict as stable across minors, which this release breaks
  under the pre-1.0 clause. The old shape named sorts that no theory
  declared, so there is no version of it worth preserving behind a flag.

## [0.11.0] - 2026-09-07

### Fixed

- **A `TaggedUnion` root with no variants registered yet is a usable
  field type.** Classification consulted `cls.__variants__` and rejected
  an empty registry, so whether `parser: ParserSpec` was legal depended
  on whether anything had imported a variant before the enclosing class
  body ran. The failure surfaced at import time as a
  `TypeNotSupportedError`, and it hit `ParserSpec | None`,
  `tuple[ParserSpec, ...]` and `dict[str, ParserSpec]` alike. Nothing
  else in the machinery needed the registry to be populated: the encode
  and decode paths already read it live, which is what makes mutually
  recursive variants work in any declaration order. The layered case is
  the one this blocked, where the root belongs to a low layer and its
  variants to higher layers the low layer must not import. ([#64])
- **The union's sum sort in the parent Theory names the variants
  registered when the Theory is built**, not the ones that happened to
  exist when the field was classified. A `TypeTranslation` may now carry
  an `auxiliary_spec` provider that `build_theory_spec` calls, and both
  `TaggedUnion` paths (single root, and `A | B` over two roots) supply
  one. Read the pair through the new `TypeTranslation.resolve_auxiliary`
  rather than the `auxiliary_sorts` / `auxiliary_ops` attributes. A root
  with nothing registered contributes a closed sum over no constructors;
  `__theory__` still caches on first read, so read it after the variants
  are imported. ([#64])
- **A malformed tagged-union payload reaches the caller as a
  `ValidationError`.** The decoders built a message naming the missing
  or unmatched discriminator and then discarded it, raising a bare
  `KeyError` carrying only the tag. `KeyError` is neither `TypeError`
  nor `ValueError`, so it also escaped the wrapper that turns a decoder
  refusal into a validation entry, and `model_validate_json` propagated
  it unchanged. The same defect sat on the recursive-alias decoder's
  unknown-constructor branch. All of them now raise `ValueError` with
  the message they had already built, and `model_validate_json` reports
  it against the offending field. Callers matching on `KeyError` should
  match on `didactic.ValidationError` (or `ValueError` at the
  translation layer). ([#64])
- Encoding a dict payload whose discriminator matches no variant names
  the tag it missed, rather than reporting that a value of type `dict`
  is not a registered variant. ([#64])

[#64]: https://github.com/panproto/didactic/issues/64

## [0.10.1] - 2026-08-26

### Changed

- panproto is now required at `>=0.72.0`, up from `>=0.71.0`. The 0.72.0 release carries twenty-six breaking API changes across the engine, none of which touch the surface didactic uses: the full suite passes and the type checker reports no errors against it. The floor moves anyway, because the previous open lower bound resolved installations to a version this project's own CI had never exercised.

### Documentation

- Recorded that `map` and `filter` are supported in axioms only in prefix
  form, as in `map f xs`. The pipeline form `xs & map f` parses to a partial
  application, `App(Builtin('Map', [f]), xs)`, which the axiom evaluator
  rejects with `NotImplementedError`. Pretty-printing renders the two forms
  identically, so the difference is easy to miss; a test now pins it.

## [0.10.0] - 2026-08-20

### Changed

- panproto is now required at `>=0.71.0`, up from `>=0.56.0`. Its morphism
  search became exact optimisation over a cost function network in 0.71.0,
  and two of the changes reach didactic's own API.

### Removed

- **`relax_edge_name_pruning`** on `find_correspondences` and
  `best_correspondence`. panproto deleted the edge-name domain pruner the
  flag relaxed, on the grounds that it was a soft heuristic used as a hard
  filter and that edge-name agreement already enters the search objective.
  With nothing left to relax the flag had no meaning, and passing it raised
  `TypeError` from panproto. Drop the argument; there is no replacement and
  none is needed. Edge-name agreement still carries 0.55 of the default
  objective weight, split across the edge and prop components, so a
  candidate sharing no outgoing edge name with the source still scores
  badly. It is now outscored rather than deleted from the search domain.
  Removing a filter can only enlarge the feasible set, so the best
  correspondence a search returns is the same or better than before, and
  any newly reachable ones sort below it. A longer result list is the only
  visible difference.

### Fixed

- **`map` and `filter` in axiom expressions evaluate their arguments in the
  right order.** panproto's AST puts the collection first and the function
  last, whichever order the surface syntax used, so `map f xs` and
  `xs & map f` both parse to `Builtin('Map', [xs, f])`. The evaluator read
  them the other way round and raised `NotImplementedError: bare lambda
  outside an application` on every lambda it met.
- **`check_lens_laws`'s bad-lens test catches the bad lens every run.** The
  fixture truncates a field at five characters, and the strategy it drew
  from could return ten examples all shorter than that, in which case the
  broken lens round-tripped and the test passed while catching nothing. The
  strategy now guarantees a value long enough to violate the law. This one
  predates the panproto bump.

- `max_results` on `find_correspondences` is documented as what it is: `0`
  asks for every correspondence the search enumerates, and neither `0` nor
  any explicit figure is unbounded, since panproto caps every request at
  1024.

## [0.9.1] - 2026-07-18

### Fixed

- Constructing a nested recursive `TaggedUnion` value is now linear in
  the number of nodes rather than exponential in nesting depth. A
  sum-sort field keeps its variant's fully expanded wire JSON in
  storage, so `model_dump` reads and parses that directly instead of
  decoding it back to a `Model` and re-encoding it (a round trip that
  re-walked the whole subtree at every enclosing level). The emitted
  wire form is unchanged. ([#58])
- `derived_field_names` is a pure function of the class, so it is
  materialised once at class-creation time as `__derived_field_names__`
  on the metaclass and read from there, rather than recomputed on every
  `Model.__init__` and every `model_dump`. ([#59])

[#58]: https://github.com/panproto/didactic/issues/58
[#59]: https://github.com/panproto/didactic/issues/59

## [0.9.0] - 2026-06-17

### Added

- ``CommittedDataset`` carries a ``key``: the identifier recorded for
  the dataset, surfaced by ``data_at``. ``Repository.add_data`` takes an
  optional ``key`` so a downstream that versions one record per dataset
  can tag each with its own identifier (for example an AT-URI) and map a
  committed dataset back to it; when omitted the key defaults to the
  source path. This completes the committed-data round trip and lets a
  downstream build a per-record, revision-to-revision diff from
  ``data_at`` alone. ([#54])

### Changed

- Minimum ``panproto`` version raised from ``0.54.0`` to ``0.56.0``,
  which records the per-dataset key behind ``add_data`` / ``data_at``
  and lets a commit carry staged data forward without a schema change
  (a data-only commit no longer raises ``nothing staged`` while
  ``has_staged`` reports data staged).

[#54]: https://github.com/panproto/didactic/issues/54

## [0.8.0] - 2026-06-17

### Added

- ``Repository.add_data(path)`` stages a data file for the next commit,
  the write-side counterpart to ``data_at``. It binds the file to the
  staged schema, or to HEAD's schema when none is staged, and the
  committed bytes are then readable at that revision through
  ``data_at``. A downstream that versions record values can stage and
  read them entirely through the documented surface instead of reaching
  the inner panproto handle. ([#54])

[#54]: https://github.com/panproto/didactic/issues/54

## [0.7.8] - 2026-06-17

### Added

- ``Repository.data_at(ref)`` reads the datasets committed at a
  revision without touching HEAD or the working tree, returning one
  ``CommittedDataset`` (``schema_id`` / ``data`` / ``record_count``)
  per committed dataset. This is the data-side counterpart to
  panproto's committed-schema lookup, so a downstream can reconstruct
  the record set at an arbitrary revision (for example to diff two
  revisions) without checking it out. ``CommittedDataset`` is exported
  from ``didactic.api``. ([#50])

### Changed

- Minimum ``panproto`` version raised from ``0.53.0`` to ``0.54.0``,
  which adds the ``data_at`` committed-data accessor behind the new
  ``Repository.data_at`` and corrects the ``create_annotated_tag``
  binding stub (return type and ``message`` / ``author`` argument
  order).
- ``Repository.create_annotated_tag`` returns the created
  annotated-tag object id (the id the tag ref resolves to). It
  previously returned ``None`` to sidestep the panproto stub, now
  fixed upstream.

### Fixed

- The runtime ``__version__`` constant in each distribution
  (``didactic.api``, ``didactic.pydantic``, ``didactic.settings``,
  ``didactic.fastapi``) is bumped in lockstep with the packaging
  version; the four had drifted to ``0.7.6``. A ``test_version`` guard
  now fails if a runtime constant and its packaged version diverge.

[#50]: https://github.com/panproto/didactic/issues/50

## [0.7.7] - 2026-06-16

### Added

- ``Repository`` exposes tag management: ``create_tag(name, target, *,
  force=False)`` for a lightweight tag, ``create_annotated_tag(name,
  target, *, message, tagger)`` for an annotated-tag object, and
  ``delete_tag(name)``. The three are thin pass-throughs to the
  underlying panproto handle, mirroring how ``commit``,
  ``create_branch``, and ``list_tags`` are already wrapped, so a
  downstream that tags a revision through the documented surface no
  longer has to reach the private inner handle. ([#49])

[#49]: https://github.com/panproto/didactic/issues/49

## [0.7.6] - 2026-06-16

### Changed

- Minimum ``panproto`` version raised from ``0.52.1`` to ``0.53.0``.
  The release adds a Python entry point for lexicon parsing
  (``parse_atproto_lexicon`` / ``parse_schema_document`` /
  ``Schema.from_atproto_lexicon``) and the Schema-to-Theory bridge
  (``theory_of`` / ``Schema.theory``), and bumps its build to pyo3
  0.29 for two ``RUSTSEC`` advisories. The GAT theory vocabulary
  (``ValueKind`` / ``Operation`` / ``Sort``) is unchanged, so
  didactic's forward and inbound theory paths, including closed-sum-sort
  synthesis, are unaffected.

## [0.7.5] - 2026-06-16

### Added

- The inbound synthesiser (``didactic.synthesis``: ``model_from_spec``,
  ``models_from_specs``, ``model_from_theory``) reconstructs closed sum
  sorts. A ``dx.TaggedUnion`` field rebuilds into a union root with one
  variant subclass per constructor (keyed by the discriminator value
  recovered from the constructor name), and a Model-ref recursive alias
  rebuilds into an equivalent ``type`` alias. A model carrying either
  shape now round-trips through the synthesiser at the Theory-spec
  level. Variant and arm Model payloads resolve through the shared
  ``registry`` (so an edge elsewhere binds the same class), and
  ``models_from_specs`` orders sum-arm dependencies ahead of their
  dependents so a forward-referenced arm resolves to the real class
  rather than a fieldless stub. ([#45])

### Notes

- Three lossiness limitations of the synthesiser (scalar value kinds
  collapsing to ``str``, ``Ref`` indistinguishable from ``Embed``, and
  per-field defaults / metadata being absent) are inherent to the GAT
  theory vocabulary rather than the synthesiser: a panproto ``Operation``
  carries no containment marker or metadata slot, and ``ValueKind`` has
  no temporal / decimal / uuid variant. These are tracked upstream for a
  representation didactic can adopt without smuggling private data
  through ignored spec keys.

[#45]: https://github.com/panproto/didactic/issues/45

## [0.7.4] - 2026-06-10

### Changed

- Minimum ``panproto`` version raised from ``0.52.0`` to ``0.52.1``.
  The release resyncs the ``_native.pyi`` stubs to the runtime
  (``diff_and_classify`` takes a third ``protocol`` argument;
  ``ProtolensChain.instantiate`` takes ``(schema, protocol)``;
  ``Instance.root`` / ``node_count`` / ``arc_count`` are ``int``
  properties and ``Instance.validate()`` returns the error list).
  It also tightens by-construction source emit for Rust and Julia
  (line comments no longer absorb the following items, opaque token
  trees emit verbatim, Julia parenthesised macro calls keep their
  arguments), which flows through
  ``didactic.codegen.source.emit_pretty`` and ``Model.emit_as``.

### Removed

- The two boundary casts that worked around the pre-0.52.1 stub drift
  are gone: ``classify_change`` calls ``panproto.diff_and_classify``
  with its three runtime arguments directly, and
  ``DependentLens.instantiate`` passes the ``Protocol`` through
  without re-casting it to ``Schema``. Behaviour is unchanged; the
  call sites now type-check against the corrected stubs.

## [0.7.3] - 2026-06-07

### Added

- ``find_correspondences``, ``best_correspondence``, and the
  ``Correspondence`` record wrap panproto's hom search
  (``find_morphisms`` / ``find_best_morphism``). Given two panproto
  Schemas, the search enumerates structure-preserving vertex maps,
  scored by alignment quality, with ``anchors`` to pin known pairings
  and ``monic`` / ``epic`` / ``iso`` to constrain the map's shape. A
  discovered ``Correspondence.vertex_map`` has exactly the
  ``dict[str, str]`` shape that
  ``DependentLens.auto_generate_with_hints`` takes as ``hints``, so
  the two compose into a discover-then-derive pipeline (documented in
  the lenses guide). The search is informative on multi-vertex
  schemas (hand-built protocol schemas, parse-recovered source
  schemas); the single-vertex schemas didactic builds from Model
  classes degenerate to the root pairing.

### Changed

- Minimum ``panproto`` version raised from ``0.48.3`` to ``0.52.0``.
  The bump pulls in, with direct effect on didactic's surface:

  - The hom-search bindings (``find_morphisms``,
    ``find_best_morphism``, ``TheoryMorphism``, ``SchemaMorphism``,
    ``FoundMorphism``) that back the new correspondence API.
  - The ``emit_pretty`` rewrite (grammar-derived token roles, role-pair
    spacing, structural bracket detection) and the emit-coverage sweep
    that corpus-verifies the emit fixed-point law
    (``emit(parse(emit(s))) == emit(s)``), covering every grammar the
    ``panproto`` wheel ships. This is the engine behind
    ``didactic.codegen.source.emit_pretty`` and ``Model.emit_as``.
  - ``get_builtin_protocol`` resolving tree-sitter grammar protocols
    (``get_builtin_protocol("python")`` succeeds instead of raising
    ``KeyError``).
  - ``IdGenerator`` disambiguation of repeated names at the same
    scope, which unblocks parsing any Python source that uses
    ``@typing.overload`` through ``didactic.codegen.source.parse``.
  - Resynced ``_native.pyi`` stubs. didactic's typing follows:
    ``DependentLens.auto_generate_with_hints`` declares
    ``hints: dict[str, str]`` (was ``object``), and the
    ``TheorySpec`` handoff to ``panproto.create_theory`` narrows
    through a documented boundary cast (a ``TypedDict`` is assignable
    to ``Mapping[str, object]`` and to no narrower mapping, while the
    resynced stub takes ``Mapping[str, JsonValue]``).

### Fixed

- ``__version__`` strings match the released distribution version
  across all four packages. The core ``didactic.api.__version__`` and
  the three sibling ``__init__`` modules lagged behind their
  ``pyproject.toml`` versions, so ``didactic version`` under-reported.

## [0.7.2] - 2026-05-19

### Changed

- Minimum ``panproto`` version raised from ``0.43.1`` to ``0.48.3``.
  The bump pulls in the ``panproto-parse`` ``emit_pretty`` fixes that
  affect ``didactic.codegen.source.emit_pretty`` directly: every
  iteration of ``FIELD(REPEAT(...))`` and
  ``FIELD(SEQ(SYMBOL, REPEAT(SEQ(',', SYMBOL))))`` is now rendered
  (the prior wheel dropped all but the first), abstract-schema edge
  order is preserved through ``pretty_with_protocol`` (children of
  the same parent no longer re-fuse by kind), and indent-based
  grammars open and close indent scopes on ``_indent`` / ``_dedent``
  external tokens. A regression test in ``tests/test_codegen.py``
  covers the comma-separated argument case end-to-end.

### Added

- ``DependentLens.from_dsl_json``, ``DependentLens.from_dsl_yaml``,
  ``DependentLens.from_dsl_nickel``, and ``DependentLens.from_dsl_path``
  compile a ``panproto-lens-dsl`` document into a chain. Each loader
  takes the document source (or a path; ``from_dsl_path`` dispatches
  on extension) plus the entry vertex of the source schema the chain
  is being authored against.

## [0.7.1] - 2026-05-07

### Fixed

- ``model_validate_json`` no longer crashes for Models that carry an
  opaque field. The ``null`` placeholder ``model_dump_json`` writes
  is dropped during JSON-payload conversion (the opaque
  translation's ``from_json`` would otherwise raise, by design); the
  field falls back to its declared default. A required opaque field
  with no default surfaces a clean ``missing_required``
  ``ValidationError`` on round-trip instead of a bare ``TypeError``.
  ``docs/guide/fields.md`` updated to spell out this behaviour
  precisely.

## [0.7.0] - 2026-05-07

### Added

- ``tuple[Model, ...]`` (and ``dict[str, Model]``, plain
  ``inner: Model``) now classifies any ``dx.Model`` subclass used
  directly as a field type. The classification routes through the
  same Embed-shaped translation that ``Embed[T]`` would have built,
  so the wire format and runtime semantics are identical and
  callers no longer need a single-variant ``TaggedUnion`` wrapper to
  collect heterogeneous record tuples. Models that are
  ``TaggedUnion`` roots or variants stay on the discriminated path.
  ([#38])
- ``dx.field(opaque=True)`` declares a field that holds any Python
  value by reference and skips the type-classification pipeline
  entirely. The runtime stores the value on a per-instance
  ``_opaque_storage`` side table; attribute access returns it
  identity-equal; ``with_(...)`` updates it without
  re-classification. JSON output writes ``null`` for opaque fields,
  and ``model_validate_json`` does not reconstruct the value: opaque
  fields explicitly do not round-trip through serialisation. Useful
  for fields that carry a runtime-only handle (a typeclass instance,
  a callback, a foreign object) where panproto schema integration is
  not the goal. ([#39])

### Changed

- The documentation site uses the cinder theme. The previous
  Material configuration is replaced by ``theme: name: cinder`` plus
  a small ``docs/css/`` palette covering pygments token colours and
  mkdocstrings layout. CI no longer needs the
  ``NO_MKDOCS_2_WARNING`` workaround; the same env var has been
  removed from ``ci.yml`` / ``docs.yml`` / ``release.yml`` and from
  the README's local-build snippet.

[#38]: https://github.com/panproto/didactic/issues/38
[#39]: https://github.com/panproto/didactic/issues/39

## [0.6.2] - 2026-05-06

### Fixed

- ``FieldValue``'s recursive mapping arm uses ``Mapping[str, FieldValue]``
  (covariant in its value type) instead of the invariant
  ``dict[str, FieldValue]``. ``dict`` is invariant in ``V``, so any
  concrete ``dict[str, X]`` (where ``X`` is a structural subset of
  ``FieldValue``) was rejected by type checkers at every
  ``Model.with_(field=value)`` call site, forcing callers to insert
  ``cast("dict[str, FieldValue]", ...)`` boilerplate. The runtime
  contract is unchanged: every ``dict`` is also a ``Mapping``, and
  the encoder pipeline's ``isinstance(v, dict)`` checks keep matching
  real ``dict`` payloads. ([#36])

[#36]: https://github.com/panproto/didactic/issues/36

## [0.6.1] - 2026-05-06

### Fixed

- ``ModelMeta``'s ``@dataclass_transform`` now declares
  ``kw_only_default=True`` (it previously declared
  ``kw_only_default=False``). Without this, type checkers in strict
  mode rejected every subclass that added a non-default field after
  a parent's default-bearing field with
  ``"Fields without default values cannot appear after fields with
  default values"`` (``reportGeneralTypeIssues``). The runtime
  ``Model.__init__`` already accepted only keyword arguments, so the
  flag flip just aligns the static contract with the runtime
  behaviour. The natural shape (``Base`` carries auto-id /
  timestamps with defaults; ``Subclass`` adds domain fields) now
  passes pyright's strict-mode analysis without per-line
  suppressions. ([#34])

[#34]: https://github.com/panproto/didactic/issues/34

## [0.6.0] - 2026-05-06

### Added

- Field annotations of the form ``A | B`` where both ``A`` and ``B``
  are ``TaggedUnion`` roots are now classified as a multi-root
  discriminated union. The two arms must share the same discriminator
  field name (checked at class-creation time) and their
  discriminator-value sets must be disjoint (checked lazily, only on
  encode/decode of an actually colliding value, so a model whose
  union-typed field is never encoded with a colliding variant remains
  usable). Encode and decode both consult the live merged variant
  registry, so variants registered after the field's parent class is
  classified participate fully. ([#30])
- ``@dx.model_validator(mode="after")`` decorates a class method as a
  class-level validator that receives the constructed instance and
  runs after every per-field validator and every ``__axioms__`` check.
  ``raise ValueError`` / ``raise TypeError`` from the body surfaces
  as a ``ValidationError`` entry with ``type="validator_error"`` and
  empty ``loc``. Multiple model validators on one class collect into
  a single error. Subclass inheritance and the silent-shadow
  override-without-marker policy work the same as for ``@validates``.
  Use this for cross-field invariants that aren't expressible in the
  ``__axioms__`` surface syntax. The shape mirrors Pydantic v2's
  ``@model_validator(mode="after")``. ([#31])

### Fixed

- The axiom evaluator now resolves ``length xs`` (panproto's
  long-form length builtin) the same as ``len xs``. Both compile to
  Python ``len(...)``. ([#31])
- ``isNone`` / ``isNull`` / ``isSome`` / ``isJust`` builtins resolve
  to the obvious ``value is None`` / ``value is not None`` predicates
  in axiom expressions. The Python-friendly ``is null`` /
  ``is not null`` preprocessor rules from v0.5.1 already covered the
  most common spelling; these add the explicit-call form for axioms
  that prefer it. ([#31])

### Changed

- ``docs/guide/unions.md`` documents the union-of-TaggedUnion-roots
  shape with the disjoint-values requirement spelled out.
- ``docs/guide/validators.md`` documents ``@dx.model_validator`` and
  the cross-field-invariants decision tree (axiom for surface-syntax
  expressible, model_validator for Python-needed).

[#30]: https://github.com/panproto/didactic/issues/30
[#31]: https://github.com/panproto/didactic/issues/31

## [0.5.2] - 2026-05-05

### Fixed

- ``Embed[Root]`` where ``Root`` is a ``TaggedUnion`` no longer
  downcasts variant instances to the root class. The Embed encoder
  always wrote the variant's full storage dict (including the
  variant-specific fields), but the decoder reconstructed the value
  via ``Root.from_storage_dict`` -- the root has no field specs of
  its own, so the variant fields became unreachable on the recovered
  instance. The Embed translation now inspects the stored
  discriminator value at decode time and dispatches to the matching
  variant in ``Root.__variants__``, mirroring the live-registry fix
  used elsewhere in the TaggedUnion path. ``tuple[Embed[Root], ...]``,
  ``dict[str, Embed[Root]]``, and bare ``Embed[Root]`` fields all
  preserve the variant subclass identity through construction,
  storage round-trip, and JSON round-trip. Plain ``Embed[T]`` (no
  TaggedUnion) keeps the legacy single-class path unchanged. ([#27])

[#27]: https://github.com/panproto/didactic/issues/27

## [0.5.1] - 2026-05-05

### Fixed

- ``__axioms__`` can now reference Optional fields. The previous
  evaluator only handled bare comparison and arithmetic; ``a == null``
  parsed but failed at evaluation, and ``a != null`` failed even at
  parse time. The expression-language pipeline now does two things:
  a Python-friendly preprocessor rewrites ``!=`` -> ``/=``,
  ``and``/``or`` -> ``&&``/``||``, ``null``/``None`` -> ``Nothing``,
  and ``X is null`` / ``X is not null`` -> the corresponding
  ``Nothing`` comparison; the evaluator handles the full panproto
  Expr surface (``Just``/``Nothing``, ``App``-style builtins
  including ``min``/``max``/``abs``/``elem``/``len``,
  ``if/then/else`` (``Match``), ``let`` bindings, lambdas in
  ``map``/``filter``, list literals ``[1, 2, 3]``, field access
  ``a.b``, and the ``++`` (``Concat``) operator). The preprocessor
  respects string literals: substitutions never fire inside ``"..."``
  or ``'...'``. ([#26])

### Changed

- ``docs/guide/axioms.md`` documents the full surface (operators,
  Python-friendly synonyms, an Optional-field worked example) and
  narrows the "what axioms cannot do" section to the truly missing
  constructs (``forall``/``exists``, multi-arm ``case``,
  graph-traversal builtins).

[#26]: https://github.com/panproto/didactic/issues/26

## [0.5.0] - 2026-05-05

### Added

- ``pathlib.Path`` (and any ``PurePath`` subclass: ``PurePosixPath``,
  ``PureWindowsPath``, etc.) is a first-class scalar field type. Wire
  format is ``str(path)``; decoding restores the same ``PurePath``
  subclass. ([#21])
- ``enum.StrEnum`` and ``enum.IntEnum`` are first-class scalar field
  types. String-valued and int-valued plain ``enum.Enum`` subclasses
  also work; mixed-value enums raise ``TypeNotSupportedError``. The
  encoder accepts either an enum member or its raw value, so
  ``M.model_validate({"color": "red"})`` works the same as
  ``M(color=Color.RED)``. ([#23])

### Fixed

- TaggedUnion-typed fields now JSON-round-trip correctly when the
  variant is itself a TaggedUnion. ``model_validate_json`` walks
  each nested ``{"kind": "...", ...}`` payload through the
  discriminator registry, instead of handing the dict straight to
  the variant-encoder (which expected a fully-constructed instance).
  Direct construction with a dict child works too:
  ``BinOp(left={"kind": "lit", "value": 1}, ...)`` dispatches the
  same way. ([#22])
- TaggedUnion-typed fields consult ``cls.__variants__`` *live* at
  encode and decode time, not snapshotted at field-classify time.
  Variants registered after a parent variant's field was classified
  (the canonical case is mutually recursive AST shapes:
  ``BinaryOp`` -> ``ListLiteral`` and ``ListLiteral`` -> ``BinaryOp``)
  participate fully, in either definition order. ([#24])

### Changed

- ``docs/guide/types.md`` documents the Path family and the
  StrEnum / IntEnum / value-typed Enum branches alongside a
  worked ``StrEnum`` example.
- ``docs/guide/unions.md`` documents recursive and mutually
  recursive variants, dict-dispatch on construction, and the JSON
  round-trip contract.

[#21]: https://github.com/panproto/didactic/issues/21
[#22]: https://github.com/panproto/didactic/issues/22
[#23]: https://github.com/panproto/didactic/issues/23
[#24]: https://github.com/panproto/didactic/issues/24

## [0.4.3] - 2026-05-05

### Fixed

- ``dx.TaggedUnion`` variant discriminator now accepts every spelling
  of ``Literal[...]``: bare ``Literal["x"]``, qualified
  ``typing.Literal["x"]``, and aliased imports
  (``from typing import Literal as L``). Under
  ``from __future__ import annotations`` the discriminator
  annotation arrives as a string; the variant check now evaluates
  that string in the class's defining module before applying the
  ``get_origin(...) is Literal`` check, instead of pattern-matching
  on the source text. Useful when the variant Model has a class
  also named ``Literal`` (e.g. an AST module exporting ``Literal``,
  ``Variable``, ``BinaryOp`` from a discriminator-tagged ``ASTNode``
  union root) so the user can keep the public API name. ([#18])

[#18]: https://github.com/panproto/didactic/issues/18

## [0.4.2] - 2026-05-05

### Fixed

- ``@dx.validates`` is no longer a silent no-op. The metaclass now
  walks ``target.__mro__`` for methods carrying the
  ``__didactic_validator__`` marker and stores them on the class as
  ``__field_validators__``; ``Model.__init__`` and ``Model.with_(...)``
  invoke them in the right order: ``dx.field(converter=...)`` first,
  then ``mode="before"`` validators on the raw value, then the
  encoder, then ``mode="after"`` validators on the canonical decoded
  value (re-encoded if the validator returned a different value).
  Validators may ``raise ValueError`` / ``raise TypeError`` to reject
  the input; failures surface as ``ValidationError`` entries with
  ``type="validator_error"`` and ``loc=(field_name,)``. Instance,
  ``@classmethod``, and ``@staticmethod`` shapes all work. Subclasses
  inherit a parent's validators; a subclass override that re-applies
  ``@validates`` replaces the inherited method, and a subclass that
  shadows the method without ``@validates`` deliberately disables
  validation for that field. ([#17])

### Changed

- ``docs/guide/validators.md`` was rewritten to document the
  ``raise ValueError`` / return-value-replaces-stored-value contract
  (the previous draft described a ``return bool`` shape that the
  runtime never implemented), and to cover ``mode="before"``,
  multi-field validators, multiple-validator chaining, inheritance
  semantics, and the three method shapes.

[#17]: https://github.com/panproto/didactic/issues/17

## [0.4.1] - 2026-05-05

### Fixed

- ``tuple[T, ...]``-typed fields now coerce list input to tuple at the
  encoder boundary instead of raising a bare ``AssertionError``.
  Mirrors Pydantic's affordance so call sites migrating across don't
  have to rewrite every ``indices=[0, 1, 2]`` literal. Non-iterable
  input still fails, but as a ``dx.ValidationError`` carrying the
  field name and a ``type_error`` entry, not as an ``AssertionError``
  from inside the encoder. ([#15])
- ``frozenset[T]``-typed fields coerce list, set, and tuple input the
  same way. Bare strings are still rejected (they would otherwise
  silently explode into ``frozenset({"a", "b", "c"})``).

[#15]: https://github.com/panproto/didactic/issues/15

## [0.4.0] - 2026-05-05

### Added

- ``ModelConfig.extra="ignore"`` is honoured: keyword arguments at
  construction (and dict keys at ``model_validate``) that don't match
  a declared field are silently dropped. ``with_()`` stays strict
  regardless; an unknown kwarg there is always a programming error.
  ([#11])
- Generic Models auto-parameterise on subscript. Both PEP 695 syntax
  (``class Range[T: int | float](dx.Model): ...``) and the legacy
  ``Generic[T]`` mixin form work. ``Range[int](min=0, max=10)`` returns
  an instance of a synthesised concrete subclass; the subclass is
  cached per type-arg tuple on the generic parent so repeated
  subscripts return the same class object and its ``Theory`` is built
  once. Substitution walks through nested generic shapes:
  ``tuple[T, ...]``, ``dict[str, T]``, ``T | None``,
  ``Annotated[T, *meta]``, ``Embed[T]``, ``Ref[T]``, and unions of
  these are all rewritten correctly. Class-level defaults
  (``min: T = 0``) and ``dx.field(...)`` metadata (``default``,
  ``default_factory``, ``description``, ``alias``, ``examples``,
  ``deprecated``, ``nominal``, ``usage_mode``, ``extras``,
  ``converter``) propagate from the generic parent onto the
  synthesised subclass. ([#12])
- ``read_class_annotations`` is part of the public surface (lifted
  from the underscore-prefixed ``_read_class_annotations``) and the
  metaclass's annotation-reader return type is
  ``dict[str, type | TypeVar | ForwardRef]`` to reflect what the
  PEP 695 generic-parameter path produces.

### Fixed

- Inherited field defaults survive on subclass. ``Child(Base)`` where
  ``Base`` declares ``id: str = "default-id"`` constructs cleanly
  with the inherited default. ``ModelMeta.collect_field_specs`` walks
  ancestor classes by copying their already-finalised ``FieldSpec``;
  it only re-runs ``_build_field_spec`` for the target class's own
  annotations. (Reading ``__dict__`` for ancestor classes lost their
  defaults because the metaclass strips field defaults from the
  class dict at the end of each Model's class-creation step.) ([#13])
- The deferred-TypeVar branch in ``_build_field_spec`` carries
  through every ``Field`` attribute (default, default_factory,
  converter, alias, description, examples, deprecated, nominal,
  usage_mode, extras), so a generic with ``value: T = dx.field(default=42,
  description="...")`` keeps that metadata available for
  parameterisation.

### Removed

- The leftover ``# Tracked in panproto/didactic#1.`` comment blocks
  from the v0.3.2 suppression unwind are stripped from every file in
  the workspace. They documented suppressions that no longer exist.

[#11]: https://github.com/panproto/didactic/issues/11
[#12]: https://github.com/panproto/didactic/issues/12
[#13]: https://github.com/panproto/didactic/issues/13

## [0.3.2] - 2026-05-04

### Changed

- panproto pin bumped to ``>=0.43.1``. panproto 0.43.1 ships
  corrected ``_native.pyi`` stubs for ``create_theory``
  (``Mapping[str, object]``) and ``colimit_theories``
  (``(t1, t2, shared)``), so didactic now calls these directly
  again. Tracking issue panproto/panproto#72 closed upstream.

### Fixed

- All strategic per-file pyright suppressions tracked under ([#1])
  are now removed and the underlying issues are fixed structurally.
  ``uv run pyright`` reports 0 errors with no per-file
  ``# pyright: report*=false`` directives outside the documented
  ``CONTRIBUTING.md`` carve-out (the ``field()`` overload pattern,
  which pyright in strict mode cannot reconcile with the
  ergonomics that drive the carve-out's existence).
- The fixes touch every package: typed ``cast`` boundaries where
  panproto returns wider types than didactic's narrower public
  surface, ``isinstance`` narrowing on ``model_dump`` results in
  tests, ``Model.model_validate({...})`` swaps for negative tests
  passing wrong-typed kwargs, public re-exports of
  underscore-prefixed names that tests already reach for, and a
  handful of small refactors (a typed kwargs dict in
  ``_resolve_config``, a structured cast at the metaclass
  annotation boundary, ``__provenance__`` gated behind
  ``TYPE_CHECKING`` so the metaclass does not register it as a
  Model field).
- ``TypeForm`` widened to include ``TypeAliasType`` and
  ``GenericAlias``. The static type now matches what
  ``classify`` / ``unwrap_annotated`` accept at runtime.
- ``FieldSpec.annotation`` widened to ``TypeForm | TypeVar |
  ForwardRef``. The metaclass walks generic-parameter and
  forward-string annotations as a real path; the type now reflects
  it.
- ``Repository.resolve_ref`` raises ``panproto.VcsError`` when
  the underlying call returns ``None`` instead of silently
  violating its ``-> str`` return type.
- Removed an unused ``_class_axiom_eq`` helper from
  ``theory/_theory.py``. The helper was a stub for a future
  eqs-emission path; it lives in the git history and will return
  when the panproto-Expr parser hookup lands.
- ``Lens[A, B]`` is now ``Lens[A, B, C]`` in
  ``check_lens_laws`` so the complement type carries through to
  ``dx.testing.check_lens_laws``; tests parameterise as
  ``dx.Lens[User, User, str]``.
- Settings package: replaced ``# type: ignore`` directives by
  routing yaml through ``importlib.import_module``, adding a real
  ``fetch`` method to the ``_Source`` base, casting at the
  ``Opaque -> JsonValue`` loader boundary, splitting the
  ``argparse.Namespace`` vs ``Mapping`` branches, and gating
  ``__provenance__`` behind ``TYPE_CHECKING`` so the metaclass
  does not register it as a Model field.

[#1]: https://github.com/panproto/didactic/issues/1

## [0.3.1] - 2026-05-01

### Fixed

- Sum-sort encoders (closed Model-ref recursive aliases and TaggedUnion
  field types) now route the chosen variant through ``model_dump_json``
  instead of bare ``model_dump``, so any nested
  ``tuple[Embed[T], ...]`` / ``dict[str, Embed[T]]`` / arbitrary
  Model-containing structure inside the variant gets the JSON-safe
  walk. Previously such payloads raised
  ``Object of type X is not JSON serializable`` from ``json.dumps``.
  ([#7])
- ``Embed[Inner]`` round-trip via ``model_dump_json`` /
  ``model_validate_json`` no longer asserts when ``Inner`` has a
  ``tuple[T, ...]`` (or any ``from_json``-coerced) field. The embed
  translation now routes inner JSON payloads through
  ``model_validate_json`` so per-field ``from_json`` runs at every
  level (e.g. JSON list to tuple coercion). ([#8])
- ``model_dump`` evaluates ``inner_kind == "sum"`` before the
  ``isinstance(value, Model)`` branch, so a Model variant of a
  sum-sort field is dumped with its constructor tag instead of
  collapsing to the variant's record dict. Previously a recursive
  alias whose Model arm was the current value lost its dispatch
  info on the dump side; the JSON round-trip then raised
  ``unknown constructor`` on decode.
- ``embed_schema_uri`` walks nested Model-containing fields via
  ``model_dump_json`` so the returned dict is always serialisable;
  previously failed with ``TypeError`` when the source instance had
  a ``tuple[Embed[T], ...]`` field.

### Changed

- Recursive Model-ref alias encoders prefer the ``tuple`` constructor
  over the ``list`` constructor when both arms are declared, even for
  Python ``list`` input. This keeps the encoded storage form
  canonical: round-tripping a Python list and re-encoding produces
  the same constructor name and the same storage string, restoring
  ``Model`` equality across the round-trip.

[#7]: https://github.com/panproto/didactic/issues/7
[#8]: https://github.com/panproto/didactic/issues/8

## [0.3.0] - 2026-05-01

### Added

- Recursive type aliases whose arms include `dx.Model` subclasses now
  translate to a panproto-native closed sum sort. The motivating shape
  is a `Component` alias mixing primitives, Models, and JSON-compatible
  containers; the alias name becomes the panproto sort, with one
  `Operation` per arm declared as a constructor and the sort's
  `SortClosure` set to `Closed` against that constructor list. Wire
  format for an arm value is a single-key JSON object whose key is
  the constructor name (matches panproto's term-of-closed-sort
  encoding). Lists round-trip as tuples to satisfy the tuple-based
  `FieldValue` invariant. Cycles in the value graph raise
  `ValueError` rather than recurse. ([#2])
- `dx.TaggedUnion` subclasses are now usable directly as a field value
  type. `dict[str, Parameter]`, `tuple[Parameter, ...]`, and a bare
  `param: Parameter` annotation all work, with dispatch via the
  variant's discriminator field. The translation contributes a closed
  sum sort and per-variant constructor ops to the parent Model's
  Theory; the on-wire format is the variant's natural `model_dump`
  (no envelope, since the discriminator is already in the payload).
  ([#5])
- `TypeTranslation` gains optional `auxiliary_sorts` and
  `auxiliary_ops` tuples that let a translation contribute extra
  panproto sort and operation declarations to the parent Model's
  Theory. Currently produced by the recursive Model-ref alias and
  TaggedUnion translations; `build_theory_spec` walks them and
  dedupes by name. Empty for every other translation.
- `inner_kind = "sum"` joins the documented set of `TypeTranslation`
  inner-kind values. `model_dump` routes sum-sort fields through their
  encoder so the constructor-tag dispatch survives JSON round-trip.

### Notes

- Recursive aliases that aren't pure JSON-shape and aren't
  Model-ref-shape (e.g. one admitting `bytes`, `Decimal`, or a
  non-Model class) continue to raise `TypeNotSupportedError` with a
  clear message.
- Panproto's `Theory.sorts` and `Theory.ops` attributes are list-typed
  at runtime, contrary to the shipped `_native.pyi` stub which marks
  them as methods. Tests that introspect a built Theory treat them
  as data.

[#2]: https://github.com/panproto/didactic/issues/2
[#5]: https://github.com/panproto/didactic/issues/5

## [0.2.0] - 2026-05-01

### Added

- Bare PEP 695 type aliases now translate transparently. `type Kind =
  Literal["a", "b", "c"]` is accepted as a Model field annotation; the
  classifier unwraps the alias before dispatching. ([#2])
- Union of primitive scalars is a translatable field type. `int | str`,
  `float | str`, `int | float | str`, and the same unions inside
  `dict[str, V]` and `T | None` are accepted. The synthesised
  panproto sort name is `"Union <a> <b> ..."` in canonical order; the
  encoder JSON-encodes the value, and the decoder dispatches on the
  resulting Python type. ([#2], [#3])
- JSON-shaped recursive type aliases translate to a single opaque
  panproto sort named after the alias. The motivating shape is the
  canonical `JsonValue` alias (`str | int | float | bool | None |
  list[X] | tuple[X, ...] | dict[str, X]` with `X` self-referential).
  The encoded form is `json.dumps(value)`; the decoder parses and
  recursively coerces lists to tuples to satisfy didactic's
  tuple-based `FieldValue` type. Recursive aliases that are *not*
  JSON-shaped (e.g. one admitting `bytes`) raise
  `TypeNotSupportedError` with a clear message rather than failing
  silently. ([#2])

[#2]: https://github.com/panproto/didactic/issues/2
[#3]: https://github.com/panproto/didactic/issues/3

## [0.1.0] - 2026-05-01

### Added

- `dx.Model` and `dx.BaseModel` with frozen, immutable instances backed
  by a panproto Theory built lazily on first `__theory__` access.
- `dx.field(...)` descriptor with default, default_factory, alias,
  description, examples, deprecated flag, nominal-id flag, custom
  converters (PEP 712), and pass-through extras.
- `dx.ModelConfig` for class-level configuration.
- `dx.Ref[T]` non-owning cross-vertex references.
- `dx.Embed[T]` owned sub-vertex composition.
- `dx.TaggedUnion` discriminated unions with subclass dispatch.
- `dx.Lens[A, B]`, `dx.Iso[A, B]`, `dx.Mapping[A, B]` lens classes
  with composition, identity, and `inverse()` for `Iso` chains.
- `@dx.computed` derived attributes for serialisation.
- `dx.axiom("...")` class-level axioms collected on
  `cls.__class_axioms__`.
- `@dx.validates(field_name)` Python-side validators.
- JSON / pickle serialisation with per-field re-coercion.
- `dx.register_migration(...)` / `dx.migrate(...)`: schema migrations
  as registered lenses keyed by **structural fingerprint** of the
  Theory spec, robust to class renames and re-imports.
- `dx.save_registry(path)` / `dx.load_registry(path)`: human-readable
  registry dumps for diagnostic and audit purposes.
- `dx.Repository.init(...)` / `Repository.open(...)`: filesystem-backed
  panproto repository wrapper. `add` accepts either a panproto
  `Schema` or a `dx.Model` class (synthesised via
  `Protocol.from_theories`). Branches, refs, tags, and log all
  exposed.
- `dx.DependentLens`: schema-parametric lens family wrapping
  `panproto.ProtolensChain` (auto-generation, JSON round-trip,
  composition, fusion, instantiation).
- `dx.resolve_backrefs(target, candidates, *, via)` plus
  `dx.ModelPool` for in-memory backref resolution.
- Theory colimit on multiple inheritance: `class D(B, C)` builds the
  panproto pushout over the lowest common Model ancestor.
- `dx.testing.verify_iso(iso, strategy)` for property-test law checks.
- `didactic-pydantic.from_pydantic(...)`: structural conversion of a
  Pydantic v2 `BaseModel` to a `dx.Model` subclass.
- `didactic-pydantic.to_pydantic(...)`: the inverse direction, for
  FastAPI / OpenAPI consumers.
- mkdocs documentation site with narrative guides and a full API
  reference, validated in CI under `--strict` mode.
- Runnable examples in `examples/`.

### Known issues

- A handful of files carry per-file pyright suppressions for noise that
  the strict-mode checker cannot resolve without a deeper refactor.
  Each suppression is inline-commented with the rule list and the
  reason. Tracked in [issue #1][post-release-pyright]; the suppressions
  will be replaced with the real fixes in a v0.1.x patch release.
  [post-release-pyright]: https://github.com/panproto/didactic/issues/1

### Notes

- Targets Python 3.14 and panproto 0.40+.
- The structural fingerprint normalises a Model's display name in the
  spec before hashing, so two structurally identical Models share a
  registry entry.
