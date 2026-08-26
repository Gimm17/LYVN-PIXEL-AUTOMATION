class AutomationError(Exception):
    def __init__(
        self,
        code: str,
        public_message: str,
        retryable: bool = False,
        penalize_proxy: bool = False,
    ):
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message
        self.retryable = retryable
        self.penalize_proxy = penalize_proxy
