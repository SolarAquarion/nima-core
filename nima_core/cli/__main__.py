"""Allow running CLI modules directly with python -m nima_core.cli.<module>"""

import sys
from pathlib import Path

# Determine which module is being invoked
# This file is imported when python -m nima_core.cli is used
# For specific modules like backfill_cortical, Python handles it automatically
if __name__ == "__main__":
    from .backfill_cortical import main
    sys.exit(main())
