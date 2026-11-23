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
