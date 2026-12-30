# Development

You need Windows 10 or 11 and Python 3.10 or newer with Tkinter. The app uses only the Python
standard library.

```
git clone <address of this project>
cd <its folder>
python main.py
```

| Command | Purpose |
|---|---|
| `python -B -m unittest` | All tests, about 1 to 2 minutes. They change only dummy files below `tests/` |
| `python main.py --check` | Print drive status; writes nothing |
| `python main.py --self-test` | Open every page once with temporary data |

## Rules for changes

- No network access, and no packages beyond the standard library. Tests check this.
- Code that deletes, moves or renames files stays in the few modules listed in
  `SourceRulesTests` in `tests/test_phase8.py`.
- Every change to files is planned, shown, confirmed, checked again and then verified.
- Never edit a database migration that was released; add a new one.

## Make a release

1. Set `VERSION` in `core/__init__.py` and push it to `main`.
2. Wait until the tests are green, then push a tag with the same number, such as `v1.0`.
3. GitHub builds the installer, the portable version and the checksums, tries the installer,
   and makes a **draft** under Releases.
4. Download the draft's files, try them, then publish it.

## Code layout

| Path | Purpose |
|---|---|
| `main.py` | Start-up and the storage location prompt |
| `core/drive_manager.py` | Drive detection and health levels |
| `core/storage_scanner.py` | Read-only scanning in the background |
| `core/classifier.py` | Categories, risk and recommendations |
| `core/storage_history.py` | Comparing scans and writing the report |
| `core/interpreter.py` | Turning a typed question into a request |
| `core/assistant.py` | Answering requests, read-only |
| `core/file_manager.py` | Planning, copying, verifying, moving and undoing |
| `core/cleanup_manager.py` | The fixed list of cleanable places, and cleaning them |
| `core/duplicates.py` | Finding and recycling identical files |
| `core/monitor.py` | When free space deserves a warning |
| `core/reports.py` | The storage report |
| `core/safety.py` | What may be moved, and where to |
| `core/winfile.py` | Windows file calls |
| `core/app_paths.py` | Data locations |
| `core/settings.py`, `core/app_log.py` | Settings and log |
| `database/database_manager.py` | SQLite storage |
| `gui/` | Window, dashboard, scanner, investigation, assistant, file manager, cleanup, monitoring, history and settings pages, themes |
| `tools/make_package.py` | Makes a ZIP of the source code |
| `installer/setup.iss` | The installer |
| `.github/workflows/build.yml` | Tests, builds and prepares releases |
| `tests/` | Automated tests |
