# Program links

`program` stays domain-neutral: it depends on `core` (and Django's
`contenttypes`) only. Domain elements, such as `product.Product`,
`social_protection.BenefitPlan` and later payment plans, projects or grievance
tickets, attach to a program through one generic table, `tblProgramLink`
(`program.models.ProgramLink`).

| Column | Field | Meaning |
|--------|-------|---------|
| `UUID` | `id` | Link id (`HistoryBusinessModel`, versioned with history) |
| `ProgramID` | `program` | The program |
| `ContentTypeID` | `content_type` | The element model |
| `ObjectUUID` | `object_id` | The element **UUID**, not its primary key |
| `DateValidFrom` / `DateValidTo` | `date_valid_from` / `date_valid_to` | When the link is active |
| `isDeleted` | `is_deleted` | Soft delete |

Indexes: `(content_type, object_id)` and `(program, content_type)`. A partial
unique constraint allows one open link (not deleted, no `date_valid_to`) per
program and element. Ended links stay as history.

## Why the UUID

Some openIMIS tables have an integer key plus a `uuid` column (`Product`:
`ProdID` and `ProdUUID`). Every `HistoryModel` has a UUID primary key
(`BenefitPlan`). The UUID is the one identifier they all share. When a model
stores it as text (`Product.uuid` is a `varchar(36)`), the comparison with
`ObjectUUID` casts the element side to `uuid` on PostgreSQL
(`"ProdUUID"::uuid`), which also matches UUIDs stored in upper case. Other
back ends compare Python-built lists of strings.

`ProgramLink.element` is a `GenericForeignKey`. It only resolves models whose
primary key is the UUID. `ProgramLink.get_element()` works for every
registered model.

## Registry

Only registered models can be linked:

```python
from program.registry import register_linkable

register_linkable(
    "product.Product",
    max_programs=1,                 # programs per element at a time; None = no limit
    right=lambda: ProductConfig.gql_mutation_products_edit_perms,  # read at check time
    mutations=("CreateProductMutation", "UpdateProductMutation"),
)
```

`ProgramConfig.ready()` registers `product.Product` and
`social_protection.BenefitPlan` (both with `max_programs=1`), each only when
its module is installed. Set `register_default_linkables` to `false` in the
`program` module configuration to skip this. Another module can register its
own models from its `AppConfig.ready()`.

## Services

`program.services`:

- `ProgramLinkService(user)`: `create`, `update` (validity dates), `delete`,
  and `set_programs(entry, element_uuid, program_ids)`, used by the form
  integration. Checks the `programLink` right and the element's registered
  right, that the program is valid, that the element exists and is readable
  by the user, the validity dates, and `max_programs`.
- `elements_of(program, model, user)`: the elements of `model` linked to
  `program`, filtered by the element model's own
  `get_queryset(queryset, user)`.
- `programs_filter(queryset, user)`: keeps the elements linked to one of the
  programs the user belongs to (`user_programs(user)`, see below).
- `end_links_of(model, element_uuid)`: ends the links of an element.

## Program membership of users (UBA)

Which programs a user belongs to is a core **UserBusinessAccess** (UBA) link:
a valid row with `link_type = "PROGRAM"`, `content_type` = `program.Program`
and `object_id` = the program's `idProgram`. `program.uba` reads and writes it:

- `user_programs(user)` / `programs_filter` keep the programs the user holds an
  active `PROGRAM` link on, inside its validity window;
- with core's UBA link-type registry (`core.uba_link_types`,
  openimis/openimis-be-core_py#525), `PROGRAM` is registered on
  `program.program` at startup. That gives the model validation, the django
  admin picker, the `ubaLinkTypes` / `userBusinessAccess` GraphQL queries, and
  the UBA bag of rights: a right a role carries with `RoleRight.uba = True` is
  granted on a member program through
  `user.has_perms(rights, access_requirements=["program.program", program_id, "PROGRAM"])`;
- with a core that has the UBA table but no registry (core `develop` before
  #525), the rows are read with a plain `link_type == "PROGRAM"` query;
- `add_program_member(program, user)` creates the link (idempotent).

Links are written by an administrator, for now through the django admin or
`add_program_member`; core has no generic UBA mutation yet.

**`Program.user` is deprecated.** It is read only when the installed core has
no UBA table at all. Existing memberships are copied into UBA with:

```
python manage.py program_users_to_uba --dry-run   # report
python manage.py program_users_to_uba             # copy (idempotent)
```

The command leaves `Program.user` as it is. openimis/openimis-be-core_py#413
(`mngoe:feature-35455`) writes programs onto the user directly; the `PROGRAM`
link type is the alternative proposed here, with no dedicated user field or
table.

## Linking from the domain forms

The domain modules do not change. A create or update mutation of a
registered model may carry the program ids:

- in `mutationExtensions`, which every `OpenIMISMutation` input has and which
  never reaches the mutation itself: `{"programId": 3}` or
  `{"programIds": [3]}`. Use this for Product, whose input has no `jsonExt`;
- or in `jsonExt`, for the inputs that have one (BenefitPlan): the same keys.
  Note that BenefitPlan only accepts `jsonExt` from users holding its schema
  rights, and keeps the keys in the plan's `json_ext`.

A key present with `null` or `[]` removes the element from its programs. No
key leaves them unchanged.

`program.signals` handles this through core's per-module mutation signals,
connected in `schema.bind_signals()`:

| Signal | Receiver | Role |
|--------|----------|------|
| `signal_mutation_module_validate` | `on_mutation_validate` | Refuses the whole mutation before anything is written when the link would be refused (rights, unknown program, `max_programs`) |
| `signal_mutation_module_after_mutating` | `on_mutation_after` | Links after a successful mutation, in the request |
| `signal_mutation_module_before_mutating` | `on_mutation_before` | Registers a `transaction.on_commit` callback that links once the mutation committed |

The *after mutating* signal is only sent on the synchronous path. The Celery
worker (`core.async_mutations`, on by default in PROD) runs
`run_in_transaction` and never sends it. The `on_commit` callback covers that
path, and Django discards it if the mutation rolls back. A synchronous
mutation sends both signals, and links once.

A created element is found through the module's `xxxMutation` table
(`ProductMutation`, `BenefitPlanMutation`), which the mutation fills when the
client sends a `clientMutationId`, as the openIMIS frontend always does. An
updated element is found by the `uuid` or `id` of the input.

## Cleanup

`post_save` and `post_delete` receivers on each registered model end the
links of an element when it is deleted: `is_deleted` for a `HistoryModel`,
`validity_to` on the current row of a `VersionedModel` (the history copies are
ignored), or a hard delete. Restoring an element does not reopen its links.

## GraphQL

```graphql
query {
  programLinks(program: 3, contentType: "product") {   # or "product.product", or a content type id
    edges { node { id objectId contentType contentTypeName contentTypeLabel dateValidFrom dateValidTo } }
  }
}
```

`activeOnly` (default `true`) hides ended links. A link is listed only when
its element is readable by the user (`ProgramLink.get_queryset`, applied
through `ScopedQuerysetMixin`): seeing a program never exposes an element the
user could not read directly. Links to models that are no longer registered
are hidden.

Mutations: `createProgramLink(programId, contentType, objectId,
dateValidFrom, dateValidTo)`, `updateProgramLink(id, dateValidFrom,
dateValidTo)` and `deleteProgramLink(ids)`. They are `OpenIMISMutation`s,
logged in `MutationLog`.

## Rights

| Entity.action | Right | Config key |
|---------------|-------|------------|
| programLink.query | 162001 | `gql_query_program_links_perms` |
| programLink.create | 162002 | `gql_mutation_create_program_links_perms` |
| programLink.update | 162003 | `gql_mutation_update_program_links_perms` |
| programLink.delete | 162004 | `gql_mutation_delete_program_links_perms` |

Writing a link also needs the right registered for the element (update a
product, update a benefit plan). This applies to the form integration too, so
a role that sets the program from the product form needs 162002 as well. The
162xxx ids are a proposal: no openIMIS module uses that block today.
