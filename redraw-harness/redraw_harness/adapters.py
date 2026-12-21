"""Real endpoint adapters — KoboldCpp (A1111 img2img) and ComfyUI (workflow).

Both implement :class:`~redraw_harness.endpoints.InpaintEndpoint` over stdlib
HTTP (urllib), keeping the CP-0 dependency floor (Pillow only). Contracts are
taken from source at pinned commits, not from memory:

- **KoboldCpp** fork ``freeforall1932-design/koboldcpp`` @
  ``47d41564a5a7558eb459c3eaa776b188e107322c`` (branch ``concedo``):
  ``POST /sdapi/v1/img2img`` dispatch (``koboldcpp.py#L9006``), payload keys
  built by ``sd_build_gen_payload`` (``#L3310``: ``init_images``/``mask`` at
  ``#L3326-L3329``, ``denoising_strength`` default 0.6 at ``#L3333``,
  ``sampler_name``/``scheduler`` at ``#L3348-L3349``), response
  ``{"images": [b64], ...}`` (``#L9569``), capabilities advertise
  ``mask_image: True`` (``#L3270``). Mask convention follows A1111: white
  (255) = repaint region, matching the fork's default
  ``inpainting_mask_invert=0`` (``#L3332``).
- **ComfyUI** ``comfyanonymous/ComfyUI`` @
  ``3c786618c44d24ee483cc5a5ca9f943e10a8ee3a``:
  ``POST /upload/image`` (``server.py#L538``, response
  ``{"name","subfolder","type"}`` at ``#L515``), ``POST /prompt`` with
  ``{"prompt": <workflow>, "client_id": ...}`` → ``{"prompt_id", ...}`` or
  400 + ``node_errors`` (``server.py#L1166``), ``GET /history/{id}``
  (``server.py#L1153``), ``GET /view`` (``server.py#L601``),
  ``POST /interrupt`` (``server.py#L1264``). ``LoadImage`` returns
  ``(IMAGE, MASK)`` with ``mask = 1 - alpha`` (``nodes.py#L1761``,
  ``nodes.py#L1797``) — so the uploaded PNG carries our approved mask in its
  alpha channel, inverted: editable → transparent.

Nothing here has been called against a live model; all tests run against
local fake HTTP servers (CP-1 gate: no live model claim).
"""

from __future__ import annotations

import base64
import binascii
import copy
import io
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from PIL import Image, ImageOps

from .errors import (
    EndpointCancelled,
    EndpointProtocolError,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
)

__all__ = ["ComfyUIInpaint", "KoboldCppInpaint"]


# --------------------------------------------------------------------------
# transport helpers (stdlib only)
# --------------------------------------------------------------------------

def _strip_b64_prefix(data: str) -> str:
    if data.startswith("data:") and "," in data:
        return data.split(",", 1)[1]
    return data


def _b64_png(image: Image.Image) -> str:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _decode_b64_image(data: str) -> Image.Image:
    try:
        raw = base64.b64decode(_strip_b64_prefix(data), validate=False)
    except (binascii.Error, ValueError) as exc:
        raise EndpointProtocolError(f"response image is not valid base64: {exc}") from exc
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception as exc:  # PIL raises many types for garbage bytes
        raise EndpointProtocolError(f"response image could not be decoded: {exc}") from exc
    return im


def _http(
    url: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float,
    method: str | None = None,
) -> tuple[int, bytes]:
    """POST/GET ``url``; return ``(status, body)``. HTTP errors come back as
    status codes (the caller maps them); only transport-level failures raise."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:  # a response, not a transport failure
        try:
            body = exc.read()
        except OSError:
            body = b""
        return exc.code, body
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise EndpointTimeout(f"{url}: {reason}") from exc
        raise EndpointUnavailable(f"{url}: {reason}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise EndpointTimeout(f"{url}: {exc}") from exc
    except (ConnectionError, OSError) as exc:
        raise EndpointUnavailable(f"{url}: {exc}") from exc


def _parse_json(url: str, body: bytes, *, status: int) -> Any:
    """Parse a response body as JSON. Success responses must be JSON; error
    bodies (4xx/5xx) may be plain text and are returned decoded as-is."""
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        if 200 <= status < 300:
            raise EndpointProtocolError(
                f"{url}: response is not JSON ({body[:120]!r})"
            ) from exc
        return body.decode("utf-8", "replace")


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_s: float,
) -> tuple[int, Any]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    status, body = _http(url, data=data, headers=headers, timeout_s=timeout_s)
    return status, _parse_json(url, body, status=status)


def _multipart(
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> tuple[bytes, str]:
    """Hand-rolled multipart/form-data (stdlib has no encoder).

    ``files`` maps field name → (filename, bytes, content type).
    """
    boundary = uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
            f"{value}\r\n".encode()
        )
    for name, (filename, content, content_type) in files.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n".encode()
        )
        parts.append(content)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _ceil8(value: int, minimum: int = 8) -> int:
    return max(minimum, -(-value // 8) * 8)


def _replicate_pad(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Pad ``image`` up to ``size`` by replicating its edge pixels.

    Padding (rather than resampling) keeps every original pixel at its exact
    coordinate, so mask alignment survives the round trip; the pad is cropped
    away before compositing.
    """
    width, height = image.size
    target_w, target_h = size
    if (target_w, target_h) == (width, height):
        return image.copy()
    out = Image.new(image.mode, (target_w, target_h))
    out.paste(image, (0, 0))
    if target_w > width:
        strip = image.crop((width - 1, 0, width, height)).resize(
            (target_w - width, height), Image.NEAREST
        )
        out.paste(strip, (width, 0))
    if target_h > height:
        # take the bottom row of the *padded* canvas so the corner replicates too
        strip = out.crop((0, height - 1, target_w, height)).resize(
            (target_w, target_h - height), Image.NEAREST
        )
        out.paste(strip, (0, height))
    return out


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise EndpointCancelled("cancellation requested")


def _reject_from_payload(url: str, status: int, payload: Any) -> EndpointRejected:
    if isinstance(payload, dict):
        detail = payload.get("detail") or payload.get("error") or payload
        if isinstance(detail, dict):
            detail = detail.get("msg") or detail.get("message") or json.dumps(detail)[:200]
        message = f"{url}: HTTP {status}: {detail}"
        node_errors = payload.get("node_errors")
        if isinstance(node_errors, dict) and node_errors:
            messages = []
            for err in node_errors.values():
                if isinstance(err, dict):
                    for item in (err.get("errors") or [])[:2]:
                        if isinstance(item, dict) and item.get("message"):
                            messages.append(str(item["message"]))
            if messages:
                message += " | " + "; ".join(messages)
    elif isinstance(payload, (bytes, bytearray)):
        message = f"{url}: HTTP {status}: {payload[:200]!r}"
    elif isinstance(payload, str):
        message = f"{url}: HTTP {status}: {payload[:200]}"
    else:
        message = f"{url}: HTTP {status}"
    return EndpointRejected(message, status=status)


# --------------------------------------------------------------------------
# KoboldCpp adapter
# --------------------------------------------------------------------------

class KoboldCppInpaint:
    """A1111-compatible ``POST /sdapi/v1/img2img`` with ``init_images``+``mask``.

    The crop is edge-padded to a multiple of 8 (and at least 64 px, per the
    fork's documented ``limits.min_width``) before sending, then cropped back —
    generation happens at an SD-friendly size without moving any original
    pixel. ``cancel_event`` is checked before the request; a request already
    in flight is bounded by ``timeout_s`` (a single blocking POST cannot be
    interrupted mid-flight — cancellation takes effect at the next call).
    """

    name = "koboldcpp-img2img"

    def __init__(
        self,
        base_url: str,
        *,
        prompt: str = "masterpiece, best quality, seamless redraw",
        negative_prompt: str = "lowres, bad quality, worst quality, watermark",
        steps: int = 20,
        cfg_scale: float = 7.0,
        denoising_strength: float = 0.75,
        seed: int = -1,
        sampler_name: str = "euler",
        scheduler: str = "normal",
        timeout_s: float = 120.0,
        headers: dict[str, str] | None = None,
        cancel_event: Any = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.prompt = prompt
        self.negative_prompt = negative_prompt
        self.steps = int(steps)
        self.cfg_scale = float(cfg_scale)
        self.denoising_strength = float(denoising_strength)
        self.seed = int(seed)
        self.sampler_name = sampler_name
        self.scheduler = scheduler
        self.timeout_s = float(timeout_s)
        self.headers = dict(headers or {})
        self.cancel_event = cancel_event

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        _check_cancel(self.cancel_event)
        width, height = image.size
        padded_size = (_ceil8(width, 64), _ceil8(height, 64))
        padded = _replicate_pad(image.convert("RGB"), padded_size)
        padded_mask = _replicate_pad(mask.convert("L"), padded_size)

        payload = {
            "prompt": self.prompt,
            "negative_prompt": self.negative_prompt,
            "width": padded_size[0],
            "height": padded_size[1],
            "steps": self.steps,
            "cfg_scale": self.cfg_scale,
            "denoising_strength": self.denoising_strength,
            "seed": self.seed,
            "sampler_name": self.sampler_name,
            "scheduler": self.scheduler,
            "inpainting_mask_invert": 0,  # white = repaint (fork default)
            "init_images": [_b64_png(padded)],
            "mask": _b64_png(padded_mask),
        }
        url = f"{self.base_url}/sdapi/v1/img2img"
        status, data = _http_json(url, payload, timeout_s=self.timeout_s)
        _check_cancel(self.cancel_event)
        if status != 200:
            raise _reject_from_payload(url, status, data)
        if not isinstance(data, dict) or "images" not in data:
            if isinstance(data, dict) and (data.get("detail") or data.get("error")):
                raise _reject_from_payload(url, status, data)
            raise EndpointProtocolError(
                f"{url}: response has no 'images' field ({str(data)[:120]!r})"
            )
        images = data.get("images") or []
        if not images or not images[0]:
            raise EndpointRejected(f"{url}: generation returned no image", status=status)
        result = _decode_b64_image(images[0])
        if result.size != padded_size:
            raise EndpointProtocolError(
                f"{url}: expected image {padded_size}, got {result.size}"
            )
        return result.crop((0, 0, width, height)).convert("RGBA")


# --------------------------------------------------------------------------
# ComfyUI adapter
# --------------------------------------------------------------------------

class ComfyUIInpaint:
    """Workflow-based ComfyUI client: upload → queue → poll → fetch.

    The caller supplies an **API-format workflow** exported from ComfyUI plus
    the id of its ``LoadImage`` node. We upload one RGBA PNG per crop whose
    alpha is ``255 - mask`` (editable → transparent), because ``LoadImage``
    derives its MASK output as ``1 - alpha`` — the workflow must consume that
    MASK output (e.g. into ``VAEEncodeForInpaint``). ``cancel_event`` is
    checked before every request and on every poll tick, and maps to
    ``POST /interrupt``.
    """

    name = "comfyui-workflow"

    def __init__(
        self,
        base_url: str,
        workflow: dict[str, Any],
        *,
        image_node_id: str,
        output_node_id: str | None = None,
        prompt_node_id: str | None = None,
        prompt: str | None = None,
        timeout_s: float = 300.0,
        poll_interval_s: float = 0.5,
        headers: dict[str, str] | None = None,
        cancel_event: Any = None,
    ):
        if not isinstance(workflow, dict) or not workflow:
            raise ValueError("workflow must be a non-empty API-format dict")
        if str(image_node_id) not in workflow:
            raise ValueError(
                f"image_node_id {image_node_id!r} not present in workflow "
                f"(nodes: {', '.join(list(workflow)[:8])}...)"
            )
        if prompt_node_id is not None and str(prompt_node_id) not in workflow:
            raise ValueError(f"prompt_node_id {prompt_node_id!r} not in workflow")
        self.base_url = base_url.rstrip("/")
        self.workflow = workflow
        self.image_node_id = str(image_node_id)
        self.output_node_id = None if output_node_id is None else str(output_node_id)
        self.prompt_node_id = None if prompt_node_id is None else str(prompt_node_id)
        self.prompt = prompt
        self.timeout_s = float(timeout_s)
        self.poll_interval_s = float(poll_interval_s)
        self.headers = dict(headers or {})
        self.cancel_event = cancel_event

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        _check_cancel(self.cancel_event)
        width, height = image.size
        padded_size = (_ceil8(width), _ceil8(height))

        rgba = _replicate_pad(image.convert("RGBA"), padded_size)
        padded_mask = _replicate_pad(mask.convert("L"), padded_size)
        # LoadImage computes mask = 1 - alpha, so store our mask inverted.
        rgba.putalpha(ImageOps.invert(padded_mask))

        # 1) upload the crop (alpha-carrying PNG) into the input folder
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        body, content_type = _multipart(
            {"type": "input", "overwrite": "true"},
            {"image": (f"redraw_{uuid.uuid4().hex}.png", buf.getvalue(), "image/png")},
        )
        upload_url = f"{self.base_url}/upload/image"
        status, raw_upload = _http(
            upload_url,
            data=body,
            headers={"Content-Type": content_type, **self.headers},
            timeout_s=self.timeout_s,
        )
        _check_cancel(self.cancel_event)
        uploaded = _parse_json(upload_url, raw_upload, status=status)
        if status != 200 or not isinstance(uploaded, dict) or "name" not in uploaded:
            raise _reject_from_payload(upload_url, status, uploaded)
        ref = uploaded["name"]
        if uploaded.get("subfolder"):
            ref = f"{uploaded['subfolder']}/{ref}"

        # 2) inject the uploaded filename into a deep copy of the workflow
        workflow = copy.deepcopy(self.workflow)
        workflow[self.image_node_id].setdefault("inputs", {})["image"] = ref
        if self.prompt_node_id is not None and self.prompt is not None:
            workflow[self.prompt_node_id].setdefault("inputs", {})["text"] = self.prompt

        # 3) queue it
        prompt_url = f"{self.base_url}/prompt"
        status, queued = _http_json(
            prompt_url,
            {"prompt": workflow, "client_id": uuid.uuid4().hex},
            timeout_s=self.timeout_s,
        )
        _check_cancel(self.cancel_event)
        if status != 200:
            raise _reject_from_payload(prompt_url, status, queued)
        if not isinstance(queued, dict) or "prompt_id" not in queued:
            raise EndpointProtocolError(
                f"{prompt_url}: response has no prompt_id ({str(queued)[:120]!r})"
            )
        prompt_id = queued["prompt_id"]

        # 4) poll history until completion (cancel/timeout aware)
        outputs = self._poll_history(prompt_id)

        # 5) locate the image reference and fetch its bytes
        image_ref = self._pick_image(outputs)
        query = (
            f"?filename={urllib.parse.quote(image_ref['filename'])}"
            f"&subfolder={urllib.parse.quote(image_ref.get('subfolder', ''))}"
            f"&type={urllib.parse.quote(image_ref.get('type', 'output'))}"
        )
        view_url = f"{self.base_url}/view{query}"
        status, raw = _http(
            view_url,
            headers=dict(self.headers),
            timeout_s=self.timeout_s,
        )
        _check_cancel(self.cancel_event)
        if status != 200:
            raise EndpointRejected(f"{view_url}: HTTP {status}", status=status)
        try:
            result = Image.open(io.BytesIO(raw))
            result.load()
        except Exception as exc:
            raise EndpointProtocolError(f"{view_url}: undecodable image: {exc}") from exc
        if result.size != padded_size:
            raise EndpointProtocolError(
                f"{view_url}: expected image {padded_size}, got {result.size}"
            )
        return result.crop((0, 0, width, height)).convert("RGBA")

    # -- polling -----------------------------------------------------------

    def _poll_history(self, prompt_id: str) -> dict[str, Any]:
        url = f"{self.base_url}/history/{prompt_id}"
        deadline = time.monotonic() + self.timeout_s
        while True:
            _check_cancel(self.cancel_event)
            if time.monotonic() >= deadline:
                raise EndpointTimeout(
                    f"{url}: no completion within {self.timeout_s}s"
                )
            status, data = _http_json(url, None, timeout_s=self.timeout_s)
            _check_cancel(self.cancel_event)
            if status != 200:
                raise _reject_from_payload(url, status, data)
            if isinstance(data, dict) and prompt_id in data:
                entry = data[prompt_id]
                state = entry.get("status") or {}
                if state.get("status_str") == "error":
                    raise EndpointRejected(
                        f"{url}: workflow failed: {state.get('messages')}"
                    )
                outputs = entry.get("outputs") or {}
                if outputs:
                    return outputs
                if state.get("completed"):
                    raise EndpointProtocolError(
                        f"{url}: workflow completed with no outputs"
                    )
            time.sleep(self.poll_interval_s)

    def _pick_image(self, outputs: dict[str, Any]) -> dict[str, Any]:
        nodes = (
            [self.output_node_id]
            if self.output_node_id is not None
            else list(outputs)
        )
        for node_id in nodes:
            images = (outputs.get(node_id) or {}).get("images") or []
            if images:
                return images[0]
        raise EndpointProtocolError(
            f"workflow produced no image outputs (nodes: {list(outputs)})"
        )
