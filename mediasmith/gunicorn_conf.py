import os

bind = f"0.0.0.0:{int(os.getenv('PORT', '8000'))}"
worker_class = "gthread"
workers = int(os.getenv("WEB_WORKERS", "2"))
threads = int(os.getenv("WEB_THREADS", "4"))
timeout = int(os.getenv("WEB_TIMEOUT_SECONDS", "180"))
accesslog = "-"
access_log_format = "%(t)s %(m)s %(U)s %(s)s %(L)s"
# Django validates the direct peer before accepting TLS forwarding metadata.
secure_scheme_headers = {}
forwarded_allow_ips = ""
