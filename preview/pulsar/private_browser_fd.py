#!/usr/bin/env python3
"""Pass the private proxy socket to Podman as descriptor 3."""
import os
import sys

fd = int(sys.argv[1])
os.dup2(fd, 3, inheritable=True)
os.execvp(sys.argv[2], sys.argv[2:])
