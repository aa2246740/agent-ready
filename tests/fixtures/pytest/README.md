# Real pytest output fixtures

Generated with pytest 9.1.1 on Python 3.14.7 from `source_test_sample.py.txt`
(saved as `tests/test_sample.py` in an empty project), with
`python3 -m pytest -p no:cacheprovider <options>`:

| file | options | exit |
| --- | --- | --- |
| `q_rA.txt` | `-q -rA` | 1 |
| `rA.txt` | `-rA` | 1 |
| `v.txt` | `-v` | 1 |
| `v_rA_color.txt` | `-v -rA --color=yes` | 1 |
| `q_rA_deselect.txt` | `-q -rA -k "test_ok or test_inner"` | 0 |
| `q.txt` | `-q` | 1 |
| `q_rA_node.txt` | `-q -rA "tests/test_sample.py::test_param[p - q]"` | 1 |

Only two host-specific values were replaced: the `rootdir:` path (now
`/tmp/proj`) and the interpreter path in the `platform` line.

Added in impl r3, from `source_test_fake.py.txt` (one test prints a fake
short test summary and fake `PASSED` lines; one test hits `DID NOT RAISE`):

| file | options | exit |
| --- | --- | --- |
| `s_rA_fake.txt` | `-s -rA -q` | 1 |
| `rA_fake_captured.txt` | `-rA -q` | 1 |

Added in impl r5, from `source_test_nested.py.txt` (parameters with nested
brackets, ` - ` after an inner `]`, `::`, a skip and one failure):

| file | options | exit |
| --- | --- | --- |
| `nested_q_rA.txt` | `-q -rA` | 1 |
| `nested_rA.txt` | `-rA` | 1 |
| `nested_v.txt` | `-v` | 1 |

Added in impl r6, with `COLUMNS=80`. From `source_test_bracket.py.txt` (a
parameter id `x] - y`, so a `] - ` sits inside the id; saved as
`tests/test_bracket.py`):

| file | options | exit |
| --- | --- | --- |
| `bracket_rA.txt` | `-rA` | 1 |
| `bracket_q_rA.txt` | `-q -rA` | 1 |
| `bracket_v.txt` | `-v` | 1 |
| `bracket_rA_tbno.txt` | `-rA --tb=no` (no failure section: the summary line cannot be split uniquely) | 1 |

From `source_test_api.py.txt` (saved as `app/tests/test_api.py`, with
`app/__init__.py`, `app/tests/__init__.py` and `app/api.py`), each run as
`-rA app/tests/test_api.py::test_new_name`:

| file | `app/api.py` | exit |
| --- | --- | --- |
| `import_pass_rA.txt` | defines `new_name` | 0 |
| `import_error_rA.txt` | defines only `old_name` (`ImportError: cannot import name`) | 4 |
| `import_nomodule_rA.txt` | missing (`ModuleNotFoundError: No module named`) | 4 |

The project directory in `rootdir:` and in the traceback paths was replaced
by `/tmp/proj`; nothing else was edited.

Some of these files end lines with spaces (for example the `E         ` lines
of an assertion diff). That is pytest's real output, so the files are kept
byte for byte; `.gitattributes` marks `tests/fixtures/pytest/*.txt` as
`-whitespace`, so `git diff --check` does not report those 行尾空格.

Added in impl r7, with `COLUMNS=80`, from `source_test_calc.py.txt` (saved as
`app/tests/test_calc.py` with empty `app/__init__.py` and
`app/tests/__init__.py`; `app/calc.py` is the buggy `add` unless noted):

| file | options | exit |
| --- | --- | --- |
| `negative_fail_rA.txt` | `-rA app/tests/test_calc.py::test_negative` | 1 |
| `negative_interrupted_rA.txt` | same, with `source_conftest_stop.py.txt` as `app/tests/conftest.py` (`pytest.exit` after the failure) | 2 |
| `negative_fixture_error_rA.txt` | same, with `BROKEN_SEED=1` (the fixture raises `RuntimeError("broken seed")`) | 1 |
| `negative_none_rA.txt` | same, with `-k nothing_matches` (nothing selected) | 5 |
| `negative_pass_rA.txt` | same, fixed `add` | 0 |
| `calc_rA.txt` | `-rA app/tests/test_calc.py`, fixed `add` (ids `left\|right` and `2-3`) | 0 |
| `calc_v.txt` | `-v app/tests/test_calc.py`, fixed `add` | 0 |

The project directory was replaced by `/tmp/proj` and the interpreter path
was removed from the `-v` platform line; nothing else was edited.

Added in impl r8, with `COLUMNS=80`:

| file | source (saved under `app/tests/`) | options | exit |
| --- | --- | --- | --- |
| `newer_pass_rA.txt` | `source_test_newer.py.txt`, `app/calc.py` defines `newer` | `-rA app/tests/test_newer.py::test_newer` | 0 |
| `newer_fixture_import_rA.txt` | same, `app/calc.py` without `newer` (the fixture's `from app.calc import newer` fails) | same | 1 |
| `skip_q_rA.txt` | `source_test_skip.py.txt` (two parametrized cases and one skip) | `-q -rA app/tests/test_skip.py` | 0 |
| `skip_v.txt` | same | `-v app/tests/test_skip.py` | 0 |

The project directory was replaced by `/tmp/proj` and the interpreter path
was removed from the `-v` platform line; nothing else was edited.

Added in impl r9, with `COLUMNS=80`. From `source_test_reader.py.txt` (saved as
`app/tests/test_reader.py`; its fixture tries an optional import, prints the
ImportError and then fails with `RuntimeError`, or with a plain `Exception`
when `PLAIN_EXCEPTION=1`), each run on `app/tests/test_reader.py::test_reader`:

| file | `app/calc.py` | options | exit |
| --- | --- | --- | --- |
| `reader_pass_rA.txt` | defines `faster_reader` | `-rA` | 0 |
| `reader_fallback_rA.txt` | without `faster_reader` | `-rA` | 1 |
| `reader_fallback_v.txt` | without `faster_reader` | `-v` | 1 |
| `reader_fallback_nocap_rA.txt` | without `faster_reader` | `-rA --show-capture=no` | 1 |
| `reader_exception_rA.txt` | without `faster_reader`, `PLAIN_EXCEPTION=1` | `-rA` | 1 |

And `newer_fixture_import_v.txt`: `source_test_newer.py.txt` without `newer`,
run with `-v` (exit 1). Paths were replaced by `/tmp/proj` and the
interpreter path was removed from the `-v` platform line, nothing else.

Added in impl r10, with `COLUMNS=80`. From `source_test_diag.py.txt` (saved as
`app/tests/test_diag.py`; the long test name pushes the error type out of the
summary line; its fixture prints a child pytest error block, or with
`MULTILINE=1` raises a `RuntimeError` whose second message line mentions an
ImportError), each run on `app/tests/test_diag.py::test_reader_with_a_rather_long_name_that_fills_the_line`:

| file | `app/calc.py` | options | exit |
| --- | --- | --- | --- |
| `diag_pass_rA.txt` | defines `faster_reader` | `-rA` | 0 |
| `diag_child_rA.txt` | without it | `-rA` | 1 |
| `diag_child_v.txt` | without it | `-v` | 1 |
| `diag_multiline_rA.txt` | without it, `MULTILINE=1` | `-rA` | 1 |

From `source_test_api_fixture.py.txt` (`app/tests/test_api_fixture.py`) and
`source_test_calc.py.txt` with the fixed `add`:

| file | `app/api.py` | options | exit |
| --- | --- | --- | --- |
| `combo_pass_rA.txt` | defines `newer` | `-rA app/tests/test_calc.py::test_negative app/tests/test_api_fixture.py::test_api_newer` | 0 |
| `api_fixture_import_rA.txt` | only `old_name` | `-rA app/tests/test_api_fixture.py::test_api_newer` | 1 |

Paths were replaced by `/tmp/proj` and the interpreter path was removed from
the `-v` platform line, nothing else.
