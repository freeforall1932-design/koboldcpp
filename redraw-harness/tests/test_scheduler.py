"""Scheduler tests (CP-1 / BACKLOG E-3): ordering, retry-once, timeout,
cancellation, and continue-on-error. Endpoints here are scripted in-process
fakes; one test exercises the real Kobold adapter against a closed port."""

from __future__ import annotations

import time
import unittest

from PIL import Image

from redraw_harness.adapters import KoboldCppInpaint
from redraw_harness.errors import EndpointRejected, EndpointUnavailable
from redraw_harness.scheduler import Job, SequentialScheduler
from tests.fake_server import closed_port

CROP = (32, 24)


def _image(color) -> Image.Image:
    return Image.new("RGBA", CROP, color)


def _mask(fill: int = 255) -> Image.Image:
    return Image.new("L", CROP, fill)


class ScriptedEndpoint:
    """Plays back a script of exceptions (or 'ok') one per call."""

    name = "scripted"

    def __init__(self, script: list | None = None):
        self.script = list(script or [])
        self.calls = 0
        self.seen_colors: list[tuple] = []
        self.cancel_event = None  # bound by the scheduler
        self.on_call = None       # optional hook: fn(call_index)

    def generate(self, image, mask):
        index = self.calls
        self.calls += 1
        self.seen_colors.append(tuple(image.convert("RGB").getpixel((0, 0))))
        if self.on_call is not None:
            self.on_call(index)
        if self.script:
            action = self.script.pop(0)
            if isinstance(action, BaseException):
                raise action
        # deterministic "redraw": solid magenta crop
        return Image.new("RGB", image.size, (255, 0, 255))


class TestSequentialScheduler(unittest.TestCase):
    def test_jobs_run_in_order_and_all_report(self):
        endpoint = ScriptedEndpoint()
        jobs = [
            Job(_image((10 * (i + 1), 0, 0)), _mask(), label=f"j{i}")
            for i in range(3)
        ]
        results = SequentialScheduler(endpoint, timeout_s=10).run(jobs)

        self.assertEqual([r.label for r in results], ["j0", "j1", "j2"])
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(
            endpoint.seen_colors,
            [(10, 0, 0), (20, 0, 0), (30, 0, 0)],
        )
        self.assertTrue(all(r.verified for r in results))

    def test_transient_unavailable_is_retried_once(self):
        endpoint = ScriptedEndpoint([EndpointUnavailable("refused"), "ok"])
        results = SequentialScheduler(endpoint, timeout_s=10, retries=1).run(
            [Job(_image((1, 2, 3)), _mask())]
        )
        self.assertTrue(results[0].ok)
        self.assertEqual(results[0].attempts, 2)
        self.assertEqual(endpoint.calls, 2)

    def test_deterministic_rejection_is_not_retried(self):
        endpoint = ScriptedEndpoint([EndpointRejected("bad", status=400)])
        results = SequentialScheduler(endpoint, timeout_s=10, retries=1).run(
            [Job(_image((1, 2, 3)), _mask())]
        )
        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "EndpointRejected")
        self.assertEqual(results[0].attempts, 1)
        self.assertEqual(endpoint.calls, 1)

    def test_batch_continues_after_deterministic_failure(self):
        endpoint = ScriptedEndpoint([EndpointRejected("bad", status=400)])
        jobs = [
            Job(_image((1, 2, 3)), _mask(), label="bad"),
            Job(_image((4, 5, 6)), _mask(), label="good"),
        ]
        results = SequentialScheduler(endpoint, timeout_s=10, retries=1).run(jobs)
        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "EndpointRejected")
        self.assertTrue(results[1].ok)
        self.assertTrue(results[1].verified)

    def test_timeout_fails_fast_without_waiting_for_straggler(self):
        def slow(index):
            time.sleep(1.2)  # straggler; daemon thread, must not block us

        endpoint = ScriptedEndpoint()
        endpoint.on_call = slow
        started = time.monotonic()
        results = SequentialScheduler(endpoint, timeout_s=0.25, retries=0).run(
            [Job(_image((1, 2, 3)), _mask())]
        )
        elapsed = time.monotonic() - started

        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "TimeoutError")
        self.assertEqual(results[0].attempts, 1)
        self.assertGreaterEqual(results[0].elapsed_s, 0.2)
        self.assertLess(elapsed, 1.0)  # gave up on its own schedule

    def test_cancel_before_start_skips_everything(self):
        endpoint = ScriptedEndpoint()
        scheduler = SequentialScheduler(endpoint, timeout_s=10, retries=1)
        scheduler.cancel()
        results = scheduler.run(
            [Job(_image((1, 2, 3)), _mask(), label="a"),
             Job(_image((4, 5, 6)), _mask(), label="b")]
        )
        self.assertTrue(all(r.cancelled for r in results))
        self.assertTrue(all(not r.ok for r in results))
        self.assertEqual(endpoint.calls, 0)

    def test_cancel_during_first_job_skips_the_rest(self):
        endpoint = ScriptedEndpoint()
        scheduler = SequentialScheduler(endpoint, timeout_s=10, retries=1)
        endpoint.on_call = lambda index: scheduler.cancel()  # cancel mid-batch
        results = scheduler.run(
            [Job(_image((1, 2, 3)), _mask(), label="first"),
             Job(_image((4, 5, 6)), _mask(), label="second"),
             Job(_image((7, 8, 9)), _mask(), label="third")]
        )
        self.assertTrue(results[0].ok)          # finished before cancel landed
        self.assertTrue(results[1].cancelled)   # never started
        self.assertTrue(results[2].cancelled)
        self.assertEqual(endpoint.calls, 1)

    def test_closed_port_endpoint_exhausts_retries_with_unavailable(self):
        endpoint = KoboldCppInpaint(f"http://127.0.0.1:{closed_port()}")
        results = SequentialScheduler(endpoint, timeout_s=5, retries=1).run(
            [Job(_image((1, 2, 3)), _mask())]
        )
        self.assertFalse(results[0].ok)
        self.assertEqual(results[0].error_type, "EndpointUnavailable")
        self.assertEqual(results[0].attempts, 2)

    def test_rejects_invalid_constructor_args(self):
        endpoint = ScriptedEndpoint()
        with self.assertRaises(ValueError):
            SequentialScheduler(endpoint, timeout_s=0)
        with self.assertRaises(ValueError):
            SequentialScheduler(endpoint, retries=-1)


if __name__ == "__main__":
    unittest.main()
