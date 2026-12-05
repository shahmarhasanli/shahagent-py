"""LangGraph checkpoints in the app's own database, scoped to one workspace.

A paused agent run (a refund waiting for staff approval) is saved here so it can resume after a
restart. Why not LangGraph's AsyncPostgresSaver: it runs on psycopg, whose async mode doesn't work
on Windows' default event loop, and its tables aren't tenant-owned. These tables are, so every
read and write is filtered to the workspace like any other query (app/core/tenancy.py).

Each operation opens its own short session; nothing stays open while the model is generating.
The graph runs with `durability="exit"`, so a run writes once, when it pauses or ends.
"""

from collections.abc import AsyncIterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.tenancy import tenant_session
from app.db import new_id
from app.features.ai.models import AiGraphCheckpoint, AiGraphWrite


class TenantCheckpointer(BaseCheckpointSaver[int]):
    def __init__(self, tenant_id: str):
        super().__init__()
        self.tenant_id = tenant_id

    # ---------- read ----------

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        conf = config["configurable"]
        thread_id, ns = conf["thread_id"], conf.get("checkpoint_ns", "")
        query = select(AiGraphCheckpoint).where(
            AiGraphCheckpoint.thread_id == thread_id, AiGraphCheckpoint.checkpoint_ns == ns
        )
        if checkpoint_id := get_checkpoint_id(config):
            query = query.where(AiGraphCheckpoint.checkpoint_id == checkpoint_id)
        else:
            query = query.order_by(AiGraphCheckpoint.checkpoint_id.desc()).limit(1)
        async with tenant_session(self.tenant_id) as db:
            row = await db.scalar(query)
            if row is None:
                return None
            writes = (
                await db.scalars(
                    select(AiGraphWrite).where(
                        AiGraphWrite.thread_id == thread_id,
                        AiGraphWrite.checkpoint_ns == ns,
                        AiGraphWrite.checkpoint_id == row.checkpoint_id,
                    )
                )
            ).all()
        return self._tuple(row, writes)

    def _tuple(self, row: AiGraphCheckpoint, writes: Sequence[AiGraphWrite]) -> CheckpointTuple:
        ordered = sorted(writes, key=lambda w: writes_sort_key(w.task_path, w.task_id, w.idx))

        def config_of(checkpoint_id: str) -> RunnableConfig:
            return {
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                }
            }

        return CheckpointTuple(
            config=config_of(row.checkpoint_id),
            checkpoint=self.serde.loads_typed((row.checkpoint_type, row.checkpoint)),
            metadata=self.serde.loads_typed((row.metadata_type, row.checkpoint_metadata)),
            parent_config=config_of(row.parent_checkpoint_id) if row.parent_checkpoint_id else None,
            pending_writes=[(w.task_id, w.channel, self.serde.loads_typed((w.value_type, w.value))) for w in ordered],
        )

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        query = select(AiGraphCheckpoint).order_by(AiGraphCheckpoint.checkpoint_id.desc())
        if config is not None:
            conf = config["configurable"]
            query = query.where(AiGraphCheckpoint.thread_id == conf["thread_id"])
            if "checkpoint_ns" in conf:
                query = query.where(AiGraphCheckpoint.checkpoint_ns == conf["checkpoint_ns"])
        if before is not None and (before_id := get_checkpoint_id(before)):
            query = query.where(AiGraphCheckpoint.checkpoint_id < before_id)
        async with tenant_session(self.tenant_id) as db:
            rows = (await db.scalars(query)).all()
        found = 0
        for row in rows:
            tup = await self.aget_tuple(
                {
                    "configurable": {
                        "thread_id": row.thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.checkpoint_id,
                    }
                }
            )
            if tup is None or (filter and any(tup.metadata.get(k) != v for k, v in filter.items())):
                continue
            yield tup
            found += 1
            if limit is not None and found >= limit:
                return

    # ---------- write ----------

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        conf = config["configurable"]
        thread_id, ns = conf["thread_id"], conf.get("checkpoint_ns", "")
        checkpoint_type, data = self.serde.dumps_typed(checkpoint)
        metadata_type, meta = self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))
        statement = pg_insert(AiGraphCheckpoint).values(
            id=new_id(),
            tenant_id=self.tenant_id,
            thread_id=thread_id,
            checkpoint_ns=ns,
            checkpoint_id=checkpoint["id"],
            parent_checkpoint_id=conf.get("checkpoint_id"),
            checkpoint_type=checkpoint_type,
            checkpoint=data,
            metadata_type=metadata_type,
            checkpoint_metadata=meta,
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_ai_graph_checkpoints_id",
            set_={
                "checkpoint_type": statement.excluded.checkpoint_type,
                "checkpoint": statement.excluded.checkpoint,
                "metadata_type": statement.excluded.metadata_type,
                "checkpoint_metadata": statement.excluded.checkpoint_metadata,
            },
        )
        async with tenant_session(self.tenant_id) as db:
            await db.execute(statement)
            await db.commit()
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"]}}

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        conf = config["configurable"]
        rows = []
        for i, (channel, value) in enumerate(writes):
            value_type, data = self.serde.dumps_typed(value)
            rows.append(
                {
                    "id": new_id(),
                    "tenant_id": self.tenant_id,
                    "thread_id": conf["thread_id"],
                    "checkpoint_ns": conf.get("checkpoint_ns", ""),
                    "checkpoint_id": conf["checkpoint_id"],
                    "task_id": task_id,
                    "task_path": task_path,
                    # Special channels (errors, interrupts) have fixed negative indexes and replace
                    # what was there; ordinary writes keep the first value stored.
                    "idx": WRITES_IDX_MAP.get(channel, i),
                    "channel": channel,
                    "value_type": value_type,
                    "value": data,
                }
            )
        if not rows:
            return
        async with tenant_session(self.tenant_id) as db:
            for row in rows:
                statement = pg_insert(AiGraphWrite).values(**row)
                if row["idx"] < 0:
                    statement = statement.on_conflict_do_update(
                        constraint="uq_ai_graph_writes_task_idx",
                        set_={
                            "channel": statement.excluded.channel,
                            "value_type": statement.excluded.value_type,
                            "value": statement.excluded.value,
                        },
                    )
                else:
                    statement = statement.on_conflict_do_nothing(constraint="uq_ai_graph_writes_task_idx")
                await db.execute(statement)
            await db.commit()

    async def adelete_thread(self, thread_id: str) -> None:
        async with tenant_session(self.tenant_id) as db:
            await db.execute(delete(AiGraphWrite).where(AiGraphWrite.thread_id == thread_id))
            await db.execute(delete(AiGraphCheckpoint).where(AiGraphCheckpoint.thread_id == thread_id))
            await db.commit()

    # The agent only runs async; the sync API isn't used.
    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        raise NotImplementedError("Use the async methods")

    def put(self, config, checkpoint, metadata, new_versions) -> RunnableConfig:
        raise NotImplementedError("Use the async methods")

    def put_writes(self, config, writes, task_id, task_path: str = "") -> None:
        raise NotImplementedError("Use the async methods")
