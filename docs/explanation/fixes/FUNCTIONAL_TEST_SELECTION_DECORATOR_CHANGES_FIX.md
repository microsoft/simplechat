# Test Selection Did Not See a Changed Decorator

Version: 0.261.531
Fixed in: 0.261.531

## Issue

Pull requests into Development run the Python functional test files that
`scripts/select_tests.py` selects (see
[FUNCTIONAL_TEST_SELECTION.md](../features/FUNCTIONAL_TEST_SELECTION.md)).
For a changed application module, the selector compares each top-level
definition with its version at the merge base and follows the names that differ.

A changed decorator on a top-level function or class was not a difference. A
pull request that removed `@login_required` from one route handler and edited
the body of another function in the same module selected the tests of the other
function only:

```python
old = '@bp.route("/api/a")\n@login_required\ndef a():\n    return 1\n\ndef b():\n    return 2\n'
new = '@bp.route("/api/a")\ndef a():\n    return 1\n\ndef b():\n    return 3\n'
select.changed_names(old, new)   # {'b'}; 'a' was missing
```

The miss needed a second changed name in the module. With the decorator as the
only change, no name differed and the selector fell back to the whole module,
which selected more than needed but missed nothing.

The gap was found while fixing 0.261.530 and listed under "Limits" in the
feature document.

## Root cause

`top_level_sources` cut each definition's source from `node.lineno` to
`node.end_lineno`. For a decorated function or class, `node.lineno` is the
`def` or `class` line. The decorator lines above it were in no definition's
source, so `changed_names` never compared them.

The same sources feed `names_using` and `closed_names`, which decide what uses a
changed name. A top-level handler written as

```python
@bp.route("/api/a")
@swagger_route(security=get_auth_security())
@login_required
def a(): ...
```

therefore did not count as using `swagger_route`, `get_auth_security` or
`login_required`, and a change to one of them did not reach it.

## Change

`first_line(node)` returns the line of a statement's first decorator, or its own
first line. `top_level_sources` starts each segment there. A decorator runs when
the module is imported and what it returns is what the name is bound to, so it
is part of the definition in both senses: a changed decorator changes the
definition, and the definition uses the names in its decorators.

`helper_code` cuts the definitions of test helper files the same way, and now
starts at the first decorator too. Its two name sets already included decorator
names, because they come from `ast.walk` over the node, which visits
`decorator_list`. Only its text stopped at the `def` line. That text is searched
for references to application modules and for route URLs, and a decorator can
hold either (`@pytest.mark.parametrize("module", ["functions_documents"])`).
With the change, the text and the names of a helper definition cover the same
lines.

Decorators inside a function or class were never affected: they are inside the
enclosing definition's lines. Most route handlers are defined that way, inside a
`register_route_...(app)` function: 1,031 handlers, against 107 at the top level
of a blueprint module.

## Cost

Measured on 2,045 test files with one change at a time, the old selector
against the new one:

| Change | Selected before | Selected now |
|---|---|---|
| Version bump in `config.py` | 402 | 402 |
| Body of `get_auth_security` in `swagger_wrapper.py` | 413 | 447 |
| Signature of `swagger_route` in `swagger_wrapper.py` | 419 | 453 |
| Body of `login_required` in `functions_authentication.py` | 672 | 672 |

Every file selected before is still selected. The 34 files added for
`get_auth_security` and `swagger_route` come from the blueprint modules whose
top-level handlers carry `@swagger_route(security=get_auth_security())`: those
handlers now count as using both names. The version bump and the
`login_required` change select the same files as before.

A change to a decorator alone now selects fewer files than before: the tests of
the decorated definition instead of every test of the module.

## Files modified

| File | Change |
|---|---|
| `scripts/select_tests.py` | `first_line`; `top_level_sources` and `helper_code` start a definition at its first decorator |
| `functional_tests/test_functional_suite_ci_runner.py` | `test_selector_sees_a_changed_decorator_as_a_change_to_its_definition`; two modules and three tests added to `TINY_REPOSITORY` |
| `docs/explanation/features/FUNCTIONAL_TEST_SELECTION.md` | Rule added, limit removed |
| `application/single_app/config.py` | Version 0.261.531 |

## Testing

`test_selector_sees_a_changed_decorator_as_a_change_to_its_definition` checks,
on the small application in `TINY_REPOSITORY`:

* the case above gives `{"a", "b"}`, and a decorator removed alone gives `{"a"}`;
* a changed decorator on a class changes the class;
* a decorator removed from one handler together with an edit to another function
  selects the tests of both and not the test of a third;
* a change to a decorator's own code selects the test of the handler that
  carries it and not the test of a handler that does not;
* the text of a helper fixture starts at `@pytest.fixture`.

## Validation

| | Before | After |
|---|---|---|
| `changed_names` for the case above | `{'b'}` | `{'a', 'b'}` |
| Decorator removed, nothing else changed | whole module | the decorated definition |
| Change to a decorator's code reaches top-level handlers that carry it | no | yes |

`functional_tests/test_functional_suite_ci_runner.py`: 16 passed.
