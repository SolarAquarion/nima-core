from typing import Optional, List, Dict, Any
from pathlib import Path

from ..cognition.sparse_block_memory import (
    SparseBlockMemory,
    SparseBlockConfig,
)


class NIMAVSABridge:
    def __init__(self, vsa_dimension: int = 10000):
        num_blocks = max(10, vsa_dimension // 100)
        block_dim = 100

        config = SparseBlockConfig()
        config.num_blocks = num_blocks
        config.block_dim = block_dim
        config.default_sparsity = 0.1

        self.memory = SparseBlockMemory(config)

        self.vsa_dimension = config.total_dim
        self.memory_vectors = self.memory.memory_vectors
        self.memory_metadata = self.memory.memory_metadata
        self.fillers = self.memory.fillers
        self.roles = self.memory.roles
        self.stats = self.memory.stats

    def store(
        self,
        who: str,
        what: str,
        where: str = "",
        when: str = "",
        context: str = "",
        emotions: Optional[List[str]] = None,
        emotion_vector: Optional[List[Dict]] = None,
        themes: Optional[List[str]] = None,
        importance: float = 0.5,
        raw_text: str = "",
        **kwargs,
    ) -> int:
        return self.memory.store(
            who=who,
            what=what,
            where=where,
            when=when,
            context=context,
            emotions=emotions or [],
            emotion_vector=emotion_vector or [],
            themes=themes or [],
            importance=importance,
            raw_text=raw_text,
        )

    def query(
        self,
        role: str = "WHO",
        value: str = "",
        top_k: int = 5,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        return self.memory.query(role=role, value=value, top_k=top_k)

    def semantic_query(
        self,
        query_text: str,
        top_k: int = 5,
        emotion_vector: Optional[Dict[str, float]] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        return self.memory.semantic_query(
            query_text=query_text,
            top_k=top_k,
            emotion_vector=emotion_vector,
        )


class LiluNIMAMemorySystem:
    def __init__(
        self,
        vsa_dimension: int = 10000,
        persistence_dir: Optional[str] = None,
    ):
        self.vsa_dimension = vsa_dimension
        self.persistence_dir = Path(persistence_dir) if persistence_dir else None
        self.nima_bridge: Optional[NIMAVSABridge] = None
        self._persistent_memory = None
        self._started = False

    def start(self) -> "LiluNIMAMemorySystem":
        if self._started:
            return self

        print("Starting LiluNIMAMemorySystem...")
        self.nima_bridge = NIMAVSABridge(self.vsa_dimension)

        if self.persistence_dir:
            from ..storage.persistent_memory import PersistentMemory

            self._persistent_memory = PersistentMemory(
                vsa_bridge=self.nima_bridge,
                persist_dir=str(self.persistence_dir),
            )
            self._persistent_memory.load()

        self._started = True
        print(f"Memory system ready (dimension: {self.nima_bridge.vsa_dimension})")
        return self

    def stop(self) -> None:
        if not self._started:
            return

        if self._persistent_memory:
            self._persistent_memory.save()

        self._started = False
        print("Memory system stopped")

    def remember(
        self,
        who: str,
        what: str,
        where: str = "",
        when: str = "",
        emotions: Optional[List[str]] = None,
        importance: float = 0.5,
        **kwargs,
    ) -> int:
        if not self._started or self.nima_bridge is None:
            raise RuntimeError("Memory system not started. Call start() first.")

        memory_id = self.nima_bridge.store(
            who=who,
            what=what,
            where=where,
            when=when,
            context=kwargs.get("context", ""),
            emotions=emotions or [],
            importance=importance,
            raw_text=f"{who}: {what}",
        )

        if self._persistent_memory:
            self._persistent_memory.auto_check()

        return memory_id

    def recall(
        self,
        query: str,
        top_k: int = 5,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        if not self._started or self.nima_bridge is None:
            raise RuntimeError("Memory system not started. Call start() first.")

        return self.nima_bridge.semantic_query(
            query_text=query,
            top_k=top_k,
        )

    def recall_by_person(
        self,
        who: str,
        top_k: int = 5,
    ) -> List[Dict[str, Any]]:
        if not self._started or self.nima_bridge is None:
            raise RuntimeError("Memory system not started. Call start() first.")

        return self.nima_bridge.query(role="WHO", value=who, top_k=top_k)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        return False


def create_memory_system(
    vsa_dimension: int = 10000,
    persistence_dir: Optional[str] = None,
) -> LiluNIMAMemorySystem:
    return LiluNIMAMemorySystem(
        vsa_dimension=vsa_dimension,
        persistence_dir=persistence_dir,
    ).start()


__all__ = [
    "NIMAVSABridge",
    "LiluNIMAMemorySystem",
    "create_memory_system",
]
