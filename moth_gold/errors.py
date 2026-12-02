class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class DatabaseConfigurationError(Exception):
    pass


class DatabaseRequestError(Exception):
    pass
