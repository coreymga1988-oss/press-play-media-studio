# Portable Go build dependency

`Build-Windows-EXE.bat` automatically provisions Go 1.27.4 for Windows x64 when needed. It downloads the official Go archive from `https://go.dev/dl/go1.27.4.windows-amd64.zip`, verifies its published SHA-256 checksum, and extracts the toolchain into `.build-tools\go1.27.4`. Go is not installed system-wide and no PATH change is made.

The first build needs an internet connection to download the approximately 75 MB archive. Later builds reuse the local copy. The build script also supports a pre-bundled archive placed in this folder with the exact filename `go1.27.4.windows-amd64.zip`; it verifies the same checksum before extraction.
