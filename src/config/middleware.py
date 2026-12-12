"""为响应附加内容安全策略。主责：荣欣欣。对应 SEC-REQ-03。"""


class ContentSecurityPolicyMiddleware:
    HEADER = "default-src 'self'; object-src 'none'; base-uri 'self'"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response["Content-Security-Policy"] = self.HEADER
        return response
