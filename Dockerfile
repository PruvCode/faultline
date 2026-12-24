FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --create-home app && mkdir /data && chown app /data
COPY --from=build /src/.venv /src/.venv
USER app
ENV PATH=/src/.venv/bin:$PATH FAULTLINE_HOME=/data
VOLUME /data
EXPOSE 4400
# The container's own address is not loopback, so FAULTLINE asks for a token:
#   docker run -e FAULTLINE_TOKEN=... -p 127.0.0.1:4400:4400 -v "$PWD/.faultline:/data" faultline
CMD ["faultline", "serve", "--host", "0.0.0.0", "--allow-remote"]
