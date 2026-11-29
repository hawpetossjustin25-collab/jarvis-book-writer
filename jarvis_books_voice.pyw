"""Jarvis Voice at Windows sign-in: Jarvis with no window, listening for "Hey Jarvis" (see jarvis_books/autostart.py).
A file next to the app keeps the Run-key command short (Windows ignores Run entries over 260 characters)."""
import os
import runpy
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.argv = ["jarvis_books", "--background"]
runpy.run_module("jarvis_books", run_name="__main__")
