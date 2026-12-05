#!/usr/bin/env python3
"""Prepare, update and diagnose EC718PM Lite and PM Pro with the OpenKit workflow."""
from f9_board import main


if __name__ == '__main__':
    raise SystemExit(main(pm=True))
