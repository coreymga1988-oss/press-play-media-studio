"""Deprecated one-off patcher. The coordinated shutdown fix is integrated in v0.7.10.

Do not run the historical v0.7.9 patcher: it predates the non-blocking WebView2
close flow and would overwrite the corrected shutdown implementation.
"""

if __name__ == "__main__":
    print("The v0.7.9 shutdown patcher is retired. The v0.7.10 fix is already integrated.")
