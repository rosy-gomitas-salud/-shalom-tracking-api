"""Una verificación externa debe completarse por el procedimiento autorizado."""
class CaptchaSolverError(Exception):
    status_code = 403
