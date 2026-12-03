"""gunicorn settings for the Compose deployment (`gunicorn config.wsgi:application --config python:config.gunicorn`).

Threaded workers: uploads stream through nginx without buffering, so a slow client keeps one thread busy, not
a whole process. Only nginx can reach the API (it is not published), so forwarded headers are accepted from
any address on the internal network; Django still trusts only TRUSTED_PROXY_COUNT proxies.
"""

import os

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8000")  # noqa: S104 - inside the container network only
worker_class = "gthread"
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
max_requests = 2000  # recycle workers now and then (bounded memory growth)
max_requests_jitter = 200
forwarded_allow_ips = "*"
accesslog = "-"
errorlog = "-"
access_log_format = '%({x-forwarded-for}i)s "%(r)s" %(s)s %(b)s %(M)sms'
limit_request_line = 8190
control_socket_disable = True  # no runtime control interface (gunicorn 26+ opens one in $HOME by default)
