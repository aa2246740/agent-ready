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
