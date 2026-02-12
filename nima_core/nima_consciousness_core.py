"""
NIMA Consciousness Architecture - Core Integration
====================================================

This module integrates all 8 consciousness systems into a cohesive,
generic, open-source package.

Usage:
    from nima_consciousness import ConsciousnessCore
    
    core = ConsciousnessCore(
        memory_store=your_memory_store,
        config=ConsciousnessConfig()
    )
    
    # Run consciousness cycle
    entry = core.step()
    
    # Query self-narrative
    narrative = core.get_self_narrative()
    
    # Set volitional goal
    core.set_goal("Understand X deeply", priority=0.9)

Author: Lilu
Date: Feb 12, 2026
License: MIT
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from datetime import datetime
import numpy as np

# Import all 8 systems
from cognition.consciousness_workspace import (
    GlobalWorkspace, WorkspaceEntry, Agent, 
    AffectiveCore, Affects, ConsciousnessMetacognitive
)
from cognition.phi_estimator import PhiEstimator, PhiMeasurement
from cognition.self_observer_agent import SelfObserverAgent
from cognition.self_narrative import (
    SelfNarrativeGenerator, SelfNarrative, NarrativeMetacognitive
)
from cognition.affective_binding import (
    AffectivelyModulatedAgent, EmotionalRegulator, BindingConfig
)
from cognition.theory_of_mind import (
    TheoryOfMindEngine, OtherMindModel, SocialConsciousnessWorkspace
)
from cognition.dreaming import DreamingEngine, DreamSession
from cognition.volition import VolitionalAgent, Goal, VolitionalWorkspace

from cognition.sparse_block_memory import SparseBlockMemory, SparseBlockConfig
from cognition.sparse_block_vsa import SparseBlockHDVector as HDVector


@dataclass
class ConsciousnessConfig:
    """Configuration for NIMA Consciousness Architecture."""
    
    # Workspace
    workspace_capacity: int = 4
    
    # Affective
    default_affect: int = Affects.SEEKING
    
    # Binding
    binding_config: BindingConfig = field(default_factory=BindingConfig)
    
    # Dreaming
    dream_cycles_default: int = 20
    enable_dreaming: bool = True
    
    # Volition
    enable_volition: bool = True
    max_active_goals: int = 3
    
    # Theory of Mind
    enable_theory_of_mind: bool = True
    tom_history_size: int = 100
    
    # Self-Narrative
    narrative_lookback: int = 20
    
    # Φ Measurement
    enable_phi_tracking: bool = True
    
    def __post_init__(self):
        if self.binding_config is None:
            self.binding_config = BindingConfig()


class ConsciousnessCore:
    """
    Integrated consciousness architecture.
    
    Combines all 8 systems into a unified interface:
    1. Φ Measurement
    2. Global Workspace
    3. SelfObserverAgent
    4. Self-Narrative
    5. Affective Modulation
    6. Theory of Mind
    7. Dreaming
    8. Volition
    """
    
    def __init__(self, 
                 memory_store: SparseBlockMemory,
                 config: ConsciousnessConfig = None):
        """
        Initialize consciousness core.
        
        Args:
            memory_store: Sparse block memory store
            config: Configuration object
        """
        self.memory_store = memory_store
        self.config = config or ConsciousnessConfig()
        
        # Create integrated workspace (with or without ToM)
        if self.config.enable_theory_of_mind:
            self.workspace = SocialConsciousnessWorkspace(
                capacity=self.config.workspace_capacity
            )
        else:
            self.workspace = VolitionalWorkspace(
                capacity=self.config.workspace_capacity
            )
        
        # Set default affect
        self.workspace.affective_core.set_affect(self.config.default_affect)
        
        # Initialize subsystems
        self._init_self_observer()
        self._init_narrative()
        self._init_dreaming()
        self._init_phi_tracking()
        
        # Statistics
        self.cycle_count = 0
        self.start_time = datetime.now()
        
    def _init_self_observer(self):
        """Initialize SelfObserverAgent for strange loop."""
        self.self_observer = SelfObserverAgent()
        self.workspace.add_agent(self.self_observer)
    
    def _init_narrative(self):
        """Initialize self-narrative generator."""
        self.narrative_gen = SelfNarrativeGenerator()
        self.narrative_meta = NarrativeMetacognitive(self.workspace)
    
    def _init_theory_of_mind(self):
        """Initialize Theory of Mind if enabled."""
        if self.config.enable_theory_of_mind:
            self.workspace = SocialConsciousnessWorkspace(
                capacity=self.config.workspace_capacity
            )
            # Re-add self-observer to new workspace
            self.workspace.add_agent(self.self_observer)
    
    def _init_dreaming(self):
        """Initialize dreaming engine if enabled."""
        if self.config.enable_dreaming:
            self.dream_engine = DreamingEngine(self.memory_store)
    
    def _init_phi_tracking(self):
        """Initialize Φ tracking if enabled."""
        if self.config.enable_phi_tracking:
            # Note: Requires resonator setup
            self.phi_estimator = None  # Lazy init
    
    def step(self) -> Optional[WorkspaceEntry]:
        """
        Run one consciousness cycle.
        
        Returns:
            Broadcasted WorkspaceEntry or None
        """
        self.cycle_count += 1
        return self.workspace.step()
    
    def set_goal(self, description: str, priority: float = 0.8) -> Goal:
        """
        Set a volitional goal.
        
        Args:
            description: Goal description
            priority: Goal priority (0-1)
            
        Returns:
            Created Goal
        """
        if not self.config.enable_volition:
            raise RuntimeError("Volition is disabled in config")
        
        goal_id = f"goal_{len(self.workspace.volition.goals)}"
        return self.workspace.volition.set_goal(
            goal_id=goal_id,
            description=description,
            priority=priority
        )
    
    def clear_goal(self, goal_id: str):
        """Clear a specific goal."""
        self.workspace.volition.clear_goal(goal_id)
    
    def get_self_narrative(self, lookback: int = None) -> str:
        """
        Get self-narrative ("What have I been thinking about?").
        
        Args:
            lookback: Number of recent broadcasts to include
            
        Returns:
            Natural language narrative
        """
        if lookback is None:
            lookback = self.config.narrative_lookback
        
        return self.narrative_meta.what_have_i_been_thinking(lookback)
    
    def who_am_i(self) -> str:
        """Answer: Who am I right now?"""
        return self.narrative_meta.who_am_i_right_now()
    
    def model_other_mind(self, agent_name: str, context: str = None) -> OtherMindModel:
        """
        Build Theory of Mind model for another agent.
        
        Args:
            agent_name: Agent to model
            context: Situational context
            
        Returns:
            OtherMindModel
        """
        if not self.config.enable_theory_of_mind:
            raise RuntimeError("Theory of Mind is disabled in config")
        
        return self.workspace.theory_of_mind.model_other_mind(agent_name, context)
    
    def observe_other(self, agent_name: str, content: str):
        """
        Record observation of another agent.
        
        Args:
            agent_name: Who was observed
            content: What they said/did
        """
        if self.config.enable_theory_of_mind:
            self.workspace.observe_other(agent_name, content)
    
    def dream(self, 
             initial_affect: int = Affects.SEEKING,
             duration_cycles: int = None) -> DreamSession:
        """
        Run a dreaming session.
        
        Args:
            initial_affect: Starting emotional tone
            duration_cycles: How many cycles to run
            
        Returns:
            DreamSession with all episodes
        """
        if not self.config.enable_dreaming:
            raise RuntimeError("Dreaming is disabled in config")
        
        if duration_cycles is None:
            duration_cycles = self.config.dream_cycles_default
        
        return self.dream_engine.start_dream_session(
            initial_affect=initial_affect,
            duration_cycles=duration_cycles
        )
    
    def consolidate_dream(self, session: DreamSession = None) -> List[int]:
        """
        Consolidate dream insights to memory.
        
        Args:
            session: DreamSession to consolidate (uses last if None)
            
        Returns:
            List of memory indices created
        """
        if not self.config.enable_dreaming:
            raise RuntimeError("Dreaming is disabled in config")
        
        return self.dream_engine.consolidate_to_memory(session)
    
    def get_status(self) -> Dict[str, Any]:
        """Get comprehensive status of consciousness core."""
        status = {
            'runtime': {
                'cycles': self.cycle_count,
                'start_time': self.start_time.isoformat(),
                'elapsed_seconds': (datetime.now() - self.start_time).total_seconds(),
            },
            'workspace': {
                'capacity': self.workspace.capacity,
                'buffer_size': len(self.workspace.buffer),
                'history_size': len(self.workspace.history),
                'agent_count': len(self.workspace.agents),
            },
            'affective': {
                'current': self._affect_to_string(
                    self.workspace.affective_core.current_affect
                ),
            },
        }
        
        # Add volition status if enabled
        if self.config.enable_volition:
            status['volition'] = {
                'active_goals': len(self.workspace.volition.goals),
                'current_focus': self.workspace.volition.current_focus,
            }
        
        # Add Theory of Mind status
        if self.config.enable_theory_of_mind and hasattr(self.workspace, 'theory_of_mind'):
            status['theory_of_mind'] = {
                'modeled_minds': len(self.workspace.theory_of_mind.other_minds),
            }
        
        return status
    
    def _affect_to_string(self, affect: int) -> str:
        """Convert affect bitmask to string."""
        names = []
        if affect & Affects.SEEKING:
            names.append("SEEKING")
        if affect & Affects.FEAR:
            names.append("FEAR")
        if affect & Affects.PLAY:
            names.append("PLAY")
        if affect & Affects.CARE:
            names.append("CARE")
        if affect & Affects.RAGE:
            names.append("RAGE")
        if affect & Affects.PANIC:
            names.append("PANIC")
        return "/".join(names) if names else "neutral"


# Convenience functions for quick usage
def create_consciousness_core(
    memory_path: str = None,
    enable_all: bool = True
) -> ConsciousnessCore:
    """
    Quick factory function to create a consciousness core.
    
    Args:
        memory_path: Path to sparse block memory file
        enable_all: Enable all 8 systems
        
    Returns:
        Configured ConsciousnessCore
    """
    # Load or create memory store
    if memory_path and Path(memory_path).exists():
        memory_store = SparseBlockMemory()
        memory_store.load(memory_path)
    else:
        memory_store = SparseBlockMemory()
    
    # Create config
    config = ConsciousnessConfig(
        enable_dreaming=enable_all,
        enable_volition=enable_all,
        enable_theory_of_mind=enable_all,
        enable_phi_tracking=enable_all,
    )
    
    return ConsciousnessCore(memory_store, config)


__all__ = [
    'ConsciousnessCore',
    'ConsciousnessConfig',
    'create_consciousness_core',
    'GlobalWorkspace',
    'WorkspaceEntry',
    'Agent',
    'Affects',
    'Goal',
    'DreamSession',
    'OtherMindModel',
    'SelfNarrative',
]
