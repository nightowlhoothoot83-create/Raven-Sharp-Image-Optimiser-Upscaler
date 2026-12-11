import base64
import io
import os
import unittest
from unittest.mock import patch

from PIL import Image
from fastapi import HTTPException

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/ci_dummy")
os.environ.setdefault("JWT_SECRET", "local-test-only")
import server


def png(size, color):
    img = Image.new("RGBA" if len(color) == 4 else "RGB", size, color)
    return server._png_bytes(img)


class Result:
    status_code = 200
    is_success = True

    def __init__(self, content=b""):
        self.content = content

    def json(self):
        return {"data": [{"imageURL": "https://im.runware.ai/mock.png", "cost": 0.001}]}


class MockRunware:
    def __init__(self, output):
        self.output = output
        self.task = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def post(self, url, *, headers, json):
        self.task = json[0]
        return Result()

    async def get(self, url):
        return Result(self.output)


class AIImageTests(unittest.IsolatedAsyncioTestCase):
    owner = {"id": "test", "tier": "owner", "email_verified": True}

    async def test_upscale_passes_unshrunk_image_and_requires_exact_size(self):
        mock = MockRunware(png((40, 24), (10, 20, 30)))
        supplied = png((10, 6), (3, 4, 5, 80))
        payload = server.UpscaleIn(image_base64=base64.b64encode(supplied).decode(), mime="image/jpeg")
        with patch.object(server, "RUNWARE_API_KEY", "test"), patch.object(
            server.httpx, "AsyncClient", return_value=mock
        ):
            result = await server.upscale_image(payload, self.owner, count_usage=False)
            self.assertEqual((result["width"], result["height"], result["scale"]), (40, 24, 4))
            self.assertEqual(mock.task["outputFormat"], "PNG")
            self.assertEqual(mock.task["upscaleFactor"], 4)
            self.assertTrue(mock.task["includeCost"])
            self.assertEqual(result["model"], mock.task["model"])
            self.assertEqual(result["provider_cost_usd"], 0.001)
            payload.scale = 2
            mock.output = png((20, 12), (10, 20, 30))
            half = await server.upscale_image(payload, self.owner, count_usage=False)
            self.assertEqual((half["width"], half["height"], half["scale"]), (20, 12, 2))
            self.assertEqual(mock.task["upscaleFactor"], 2)
            self.assertEqual(mock.task["inputs"]["image"], "data:image/png;base64," + payload.image_base64)
            img = Image.open(io.BytesIO(base64.b64decode(result["base64"])))
            self.assertEqual(img.getpixel((0, 0)), (10, 20, 30, 80))
            mock.output = png((10, 6), (1, 2, 3))
            with self.assertRaises(HTTPException) as err:
                await server.upscale_image(payload, self.owner, count_usage=False)
            self.assertEqual(err.exception.status_code, 502)

    async def test_background_removal_keeps_original_pixel_dimensions_and_alpha(self):
        supplied = png((12, 6), (10, 20, 30, 150))
        payload = server.RemoveBgIn(image_base64=base64.b64encode(supplied).decode(), mime="image/jpeg")
        mock = MockRunware(png((6, 3), (30, 20, 10, 0)))
        with patch.object(server, "MAX_MATTING_INPUT_PIXELS", 18), patch.object(
            server, "RUNWARE_API_KEY", "test"
        ), patch.object(server.httpx, "AsyncClient", return_value=mock):
            result = await server.remove_background_endpoint(payload, self.owner)
            img = Image.open(io.BytesIO(base64.b64decode(result["base64"])))
            self.assertEqual(img.size, (12, 6))
            self.assertEqual(img.getpixel((0, 0)), (10, 20, 30, 0))
            self.assertEqual(mock.task["outputFormat"], "PNG")
            mock.output = png((6, 3), (30, 20, 10))
            with self.assertRaises(HTTPException) as err:
                await server.remove_background_endpoint(payload, self.owner)
            self.assertEqual(err.exception.status_code, 502)

    async def test_oversized_or_invalid_input_does_not_contact_provider(self):
        with patch.object(server, "RUNWARE_API_KEY", "test"), patch.object(
            server, "MAX_AI_OUTPUT_PIXELS", 100
        ), patch.object(server.httpx, "AsyncClient") as client:
            payload = server.UpscaleIn(image_base64=base64.b64encode(png((4, 4), (1, 2, 3))).decode())
            with self.assertRaises(HTTPException) as err:
                await server.upscale_image(payload, self.owner, count_usage=False)
            self.assertEqual(err.exception.status_code, 422)
            payload.image_base64 = "not base64!"
            with self.assertRaises(HTTPException) as err:
                await server.upscale_image(payload, self.owner, count_usage=False)
            self.assertEqual(err.exception.status_code, 422)
            client.assert_not_called()
