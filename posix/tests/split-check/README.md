Fixture trees of the `posix_split` check (`_check_posix_split` in
`tools/sos_runner.py`). Each directory holds only the file of its one slip,
laid out as the backend is (`src/core/`, `src/linux/`, `glue/`), and the check
reads it as it reads the backend: the Saw as text, never compiled, and the C
compiled to an object with the glue's flags. The `posix_split_mutant_*` cases
require each to be refused by file and name.
