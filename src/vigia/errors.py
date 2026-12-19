class VigiaError(Exception):
    """Base de todos los errores de Vigía."""

class BudgetExceeded(VigiaError): ...
class CircuitOpen(VigiaError): ...
class LoopDetected(VigiaError): ...
class ApprovalRequired(VigiaError):
    """Una política exige aprobación humana y el Guard no tiene `approver` configurado."""
class ApprovalDenied(VigiaError):
    """Un humano rechazó la acción (o no se pudo pedir la aprobación: se falla cerrado)."""
class ApprovalTimeout(ApprovalDenied):
    """Nadie respondió a tiempo; se trata como rechazo."""

class ValidationFailed(VigiaError):
    def __init__(self, reason, result=None):
        super().__init__(reason); self.reason, self.result = reason, result

class Exhausted(VigiaError):
    """Se agotaron los reintentos; __cause__ trae el último error."""
