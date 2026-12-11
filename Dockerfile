# Yuma Debugger + Yuma Replay. Base: Debian trixie (glibc 2.41): the native runners need glibc 2.39+ (native/BUILD.md).

# subtensor's own epoch, one runner per runtime tag: shipped into the build zstd-compressed (native-zst/<tag>.zst,
# about 7 MB each) and unpacked here, so the server starts at once instead of unpacking on every cold boot.
FROM python:3.14-slim-trixie AS runners
COPY native-zst /native-zst
COPY scripts/web_start.py /build/scripts/web_start.py
RUN python /build/scripts/web_start.py unpack /native-zst /native-bin && ls /native-bin

FROM python:3.14-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 YUMA_NATIVE_BIN_DIR=/app/native-bin YUMA_WHY_CACHE=/app/cache
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY yumareplay ./yumareplay
# the package ships native/spec_tags.json and native/runners.json as yumareplay.native_data (pyproject.toml)
COPY native/spec_tags.json native/runners.json ./native/
RUN pip install --no-cache-dir ".[web]"
COPY --from=runners /native-bin ./native-bin
COPY static ./static
COPY data/epochs ./data/epochs
COPY data/history ./data/history
COPY data/bonds ./data/bonds
COPY data/clipping_scan.json ./data/clipping_scan.json
# pay index (every subnet's stored incentive per epoch, last 14+ days) and precomputed verdicts
COPY data/index ./data/index
COPY data/whys ./data/whys
COPY numbers.json ./
COPY scripts/web_start.py ./scripts/web_start.py
EXPOSE 8080
LABEL org.opencontainers.image.title="yuma-debugger"
CMD ["python", "scripts/web_start.py"]
