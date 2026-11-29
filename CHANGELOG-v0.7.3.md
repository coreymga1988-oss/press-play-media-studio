# PressPlayAnime Media Studio v0.7.3

## Native Windows picker import fix

- Root cause: the launcher provisions Python from the Windows embeddable distribution and enables `python313._pth`. That file completely overrides normal module search-path initialization and does not automatically include the separately extracted application directory.
- The launcher correctly embedded and extracted `windows_picker.py`, but the backend did not add the extracted `app` directory to `sys.path`. As a result, Python could execute `app.py` by absolute path while a later `from windows_picker import ...` failed with `ModuleNotFoundError`.
- Add the directory containing `app.py` to `sys.path` before importing the native picker, and import the picker at backend startup so packaging/import failures are exposed immediately rather than on the first Browse click.
- Keep all existing Browse operations on the Windows Explorer Common Item Dialog (`IFileOpenDialog`): folder, source video, executable, external audio, and external subtitle selection.
- Keep the Go launcher's embedded-payload extraction and missing-file preflight checks.

## Verification

- Added regression coverage for the isolated Python module-search-path scenario and verified root/embedded backend parity.
- Python tests and source/packaging checks are run for this source update. A real native Windows Explorer dialog still requires a Windows desktop run; this Linux environment cannot display or validate a Windows COM dialog.
