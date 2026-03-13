"""Example NIMA plugins."""

from typing import Dict, Any
from nima_core.plugin_registry import NIMAPlugin

class ExampleScorer(NIMAPlugin):
    """Example scorer plugin - counts keyword matches."""
    
    name = "example_scorer"
    version = "1.0.0"
    
    def __init__(self):
        self.keywords = []
    
    def initialize(self, config: Dict[str, Any]) -> None:
        self.keywords = config.get('keywords', [])
    
    def shutdown(self) -> None:
        pass
    
    def score_memory(self, memory: Dict, context: Dict) -> float:
        """Score based on keyword matches."""
        text = memory.get('content', '').lower()
        matches = sum(1 for kw in self.keywords if kw.lower() in text)
        return min(1.0, matches / max(1, len(self.keywords)))

class ExampleEmbedder(NIMAPlugin):
    """Example embedder plugin - returns hash-based vectors."""
    
    name = "example_embedder"
    version = "1.0.0"
    
    def initialize(self, config: Dict[str, Any]) -> None:
        self.dimension = config.get('dimension', 128)
    
    def shutdown(self) -> None:
        pass
    
    def embed(self, text: str) -> list:
        """Simple hash-based embedding."""
        import hashlib
        vec = [0.0] * self.dimension
        for i, c in enumerate(text * (self.dimension // len(text) + 1)):
            vec[i % self.dimension] += ord(c)
        return [v / max(vec) for v in vec]
    
    def get_dimension(self) -> int:
        return self.dimension

# Register examples
def register_examples():
    from nima_core.plugin_registry import get_registry
    reg = get_registry()
    reg.register(ExampleScorer())
    reg.register(ExampleEmbedder())
