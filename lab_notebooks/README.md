# Lab notebooks

Use this directory for working notebooks shared between lab computers. Git tracks
saved cells, outputs and settings as they are. **Review before running:** some
cells connect to hardware, start camera services or run shots. Do not use Run All
as a setup check. A saved result is not evidence that the notebook will run in a
fresh kernel or on a different bench.

- [Spectrum](spectrum/): single- and dual-TTL clock and camera experiments.
- [Ramsey](ramsey/): plain and operation-based working copies.
- [Yb171](yb171/): single-qubit tuning with a 10 MHz reference.

Use the same checkout layout on both computers. Some cells still refer to the
original tutorial paths or to local drivers, device databases and native modules.
Keep credentials, raw datasets and private configuration outside Git. Check
saved outputs for sensitive information before pushing to this public repository.

Repository-wide Ruff checks skip `.ipynb` files here, not Python helpers.
To inspect one notebook explicitly, pass its path to `ruff check`. The CI workflow
runs the [published tutorials](../docs/tutorials/README.md), not these lab copies.
Keep reusable Python code and changes to published lessons under the usual checks.
