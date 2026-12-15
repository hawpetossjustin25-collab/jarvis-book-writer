"""Runs one of the Horde3D kit's programs from its library form (h3dkit) inside this Python:

    python horde3d_run.py <kit folder> h3dcheck|ColladaConv [the program's own arguments]

Windows Smart App Control blocks the kit's unsigned h3dcheck and ColladaConv programs, but lets Python load the
unsigned h3dkit library, which holds the same code. Output, files and the exit code are the program's own. This
file is run by path, with no imports from Jarvis, so it starts fast and works from any folder."""
from __future__ import annotations

import ctypes
import os
import sys

LIB = "h3dkit.dll" if sys.platform == "win32" else "h3dkit.so"
ENTRIES = {"h3dcheck": "h3dcheck_main", "ColladaConv": "colladaconv_main"}


def _arg(text: str) -> bytes:
    # The kit's C code opens files with the ANSI functions, so Windows arguments go in the ANSI code page.
    return text.encode("mbcs") if sys.platform == "win32" else os.fsencode(text)


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ENTRIES:
        print(f"usage: horde3d_run.py <kit> {'|'.join(ENTRIES)} [arguments]", file=sys.stderr)
        return 2
    kit, program, args = os.path.abspath(argv[0]), argv[1], argv[2:]
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(kit)  # Horde3D.dll and Horde3DUtils.dll sit beside h3dkit.dll
    try:
        lib = ctypes.CDLL(os.path.join(kit, LIB))
    except OSError as e:
        print(f"{LIB} couldn't be loaded from {kit}: {e}", file=sys.stderr)
        return 3
    entry = getattr(lib, ENTRIES[program])
    entry.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_char_p)]
    entry.restype = ctypes.c_int
    words = [_arg(a) for a in (program, *args)]
    c_argv = (ctypes.c_char_p * (len(words) + 1))(*words, None)
    sys.stdout.flush()
    return int(entry(len(words), c_argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
