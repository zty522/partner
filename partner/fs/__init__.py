"""Filesystem capability seam."""

from .seam import (
    ERR_FS_DENIED,
    ERR_FS_IO,
    ERR_FS_NOT_DIR,
    ERR_FS_NOT_FOUND,
    FileSystem,
    FsError,
    ReadOnlyFS,
    WorkspaceFS,
    describe_fs,
)

__all__ = [
    "ERR_FS_DENIED",
    "ERR_FS_IO",
    "ERR_FS_NOT_DIR",
    "ERR_FS_NOT_FOUND",
    "FileSystem",
    "FsError",
    "ReadOnlyFS",
    "WorkspaceFS",
    "describe_fs",
]
