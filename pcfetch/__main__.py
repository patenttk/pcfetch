"""`python -m pcfetch`, the same as the installed `pcfetch` command."""

import sys

from .cli import main

sys.exit(main())
