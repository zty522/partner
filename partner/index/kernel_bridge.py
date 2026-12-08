"""Aggregate the index-layer providers consumed by the kernel storage facade.

The kernel must not import individual ``partner.index`` modules; it resolves all
storage providers through this one aggregation module, so the dependency is a
single documented edge (``partner/kernel/storage.py`` -> ``partner/index/kernel_bridge``)
that the architecture checker tracks.

Providers are thin lambdas that look the implementation up on its module at call
time, so tests can monkeypatch ``partner.index.resource_catalog.related_jobs``
exactly as before while the kernel keeps a layer-clean import graph.
"""

from partner.index import artifact_repository as _artifact_repository
from partner.index import job_repository as _job_repository
from partner.index import ledger_patch as _ledger_patch
from partner.index import resource_catalog as _resource_catalog
from partner.index import sqlite_base as _sqlite_base
from partner.index import stream_projection as _stream_projection
from partner.index import worker_patch as _worker_patch

PROVIDERS = {
    "job_repository_init": lambda workspace: _job_repository.init(workspace),
    "connect_existing": lambda workspace: _job_repository.connect_existing(workspace),
    "ResourceCatalog": lambda workspace: _resource_catalog.ResourceCatalog(workspace),
    "job_records": lambda workspace, **kwargs: _resource_catalog.job_records(workspace, **kwargs),
    "related_jobs": lambda workspace, root_event_id, **kwargs: _resource_catalog.related_jobs(
        workspace, root_event_id, **kwargs
    ),
    "register_runtime": lambda path, value: _resource_catalog.register_runtime(path, value),
    "build_jobrecord": lambda record: _worker_patch._build_jobrecord(record),
    "install_ledger_patch": lambda: _ledger_patch.install_at_event_worker_init(),
    "install_worker_patch": lambda: _worker_patch.install_job_repository_path_on_event_worker(),
    "StreamProjection": lambda workspace: _stream_projection.StreamProjection(workspace),
    "get_connection": lambda db: _sqlite_base.get_connection(db),
    "artifact_repository_init": lambda workspace: _artifact_repository.init(workspace),
}

__all__ = ["PROVIDERS"]
