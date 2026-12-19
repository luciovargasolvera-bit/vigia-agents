"""Vigía — framework de confiabilidad para agentes (trazas + control de costos + auto-reparación)."""
from .errors import (VigiaError, BudgetExceeded, CircuitOpen, LoopDetected, ApprovalRequired,
                     ValidationFailed, Exhausted, ApprovalDenied, ApprovalTimeout)
from .tracing import span, traced, headers, adopt, configure, get_sink, MemorySink, HttpSink, NullSink
from .guard import Guard, Budget, Ledger, Usage, extract_usage
from .policy import PolicyEngine, DEFAULT_RULES
from .healing import Retry, CircuitBreaker, LoopDetector, Lesson
from .control_client import ControlClient
from .approval import Approver, RemoteApprover, CallbackApprover, ConsoleApprover
from .evals import eval_scenario

__version__ = "0.3.0"
