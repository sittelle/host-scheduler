FROM python:3.15-alpine3.23@sha256:32f06114a111c2467804d06194c5584f16804a78cfaf427fb1fcbb0b3391d0f1 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apk upgrade --no-cache && python -m pip uninstall -y pip && rm -rf "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')/ensurepip/_bundled"
FROM base AS helper
RUN apk add --no-cache util-linux-misc dbus
COPY helper/power_helper.py /app/power_helper.py
CMD ["python", "/app/power_helper.py"]
FROM base AS web
RUN apk add --no-cache tzdata && addgroup -g 10001 scheduler && adduser -D -H -u 10001 -G scheduler scheduler && mkdir /data && chown 10001:10001 /data
WORKDIR /app
COPY app/ /app/
USER 10001:10001
EXPOSE 8080
CMD ["python", "server.py"]
