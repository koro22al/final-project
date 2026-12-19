class Problem(Exception):
    def __init__(self, code, message, field=None):
        super().__init__(message)
        self.code = code
        self.details = (
            []
            if field is None
            else [dict(field=field, issue="business_rule", message=message)]
        )