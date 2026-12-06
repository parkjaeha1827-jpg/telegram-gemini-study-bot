"""
Unit and Integration Tests for Telegram Gemini Solver Bot
Verifies imports, classes, commands, KaTeX rendering, card splitting, and solution endpoints.
"""

import os
import sys
import io
import json

# Ensure local directory is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gemini_solver import GeminiSolver, SYSTEM_INSTRUCTION, format_math_telegram, ChatMemory
from bot_core import TelegramBot
from renderer import (
    encode_solution_payload,
    decode_solution_payload,
    get_solution_html,
    split_solution_into_cards,
    auto_crop_png_card
)


def test_gemini_solver_init():
    print("Testing GeminiSolver initialization and Smart Dual-Mode instructions...")
    solver = GeminiSolver(api_key="test_key", model="gemini-3.1-flash-lite")
    assert solver.api_key == "test_key"
    assert solver.model == "gemini-3.1-flash-lite"
    assert "gemini-3.1-flash-lite" in solver.candidate_models
    assert "gemini-3.5-flash-lite" in solver.candidate_models
    assert solver.memory.max_messages == 20
    assert "Smart Dual-Mode" in SYSTEM_INSTRUCTION
    assert "ACADEMIC & EXAM MODE" in SYSTEM_INSTRUCTION
    assert "REALISTIC HUMAN & SASSY PERSONA" in SYSTEM_INSTRUCTION
    assert "មាត្រាច្បាប់" in SYSTEM_INSTRUCTION
    assert "វិញ្ញាសាប្រឡង" in SYSTEM_INSTRUCTION
    assert r"\frac" in SYSTEM_INSTRUCTION
    # Emotional personality rules
    assert "នែ៎" in SYSTEM_INSTRUCTION or "ឆឹស" in SYSTEM_INSTRUCTION
    assert "ហាមប្រកាសខ្លួនថាជា AI" in SYSTEM_INSTRUCTION
    assert "ប្រច័ណ្ឌ" in SYSTEM_INSTRUCTION
    assert "លួងលោម" in SYSTEM_INSTRUCTION
    assert "ប្ដូរភាសាស្វ័យប្រវត្តិ" in SYSTEM_INSTRUCTION
    assert "ឆ្លើយតបជាសំឡេង" in SYSTEM_INSTRUCTION
    assert "ច្បាប់ហាមដាច់ខាតភាសាថៃ" in SYSTEM_INSTRUCTION
    print("✓ GeminiSolver initialization & Smart Dual-Mode instructions passed.")


def test_chat_memory():
    print("Testing ChatMemory multi-turn history and limit...")
    import re
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        tmp_path = f.name

    try:
        mem = ChatMemory(max_messages=4, storage_path=tmp_path)
        mem.add_turn(chat_id=1001, user_text="សួស្តី", model_text="សួស្តី! មានរឿងអីមែនហ្នឹង?")
        mem.add_turn(chat_id=1001, user_text="នឹកអូន", model_text="នឹកតើ! មកបាត់មុខទៅណា? ឆឹស!")

        hist = mem.get_history(1001)
        assert len(hist) == 4
        assert hist[0]["role"] == "user"
        assert hist[0]["parts"][0]["text"] == "សួស្តី"
        assert hist[3]["parts"][0]["text"] == "នឹកតើ! មកបាត់មុខទៅណា? ឆឹស!"

        # Adding 3rd turn pushes older messages out beyond max_messages=4
        mem.add_turn(chat_id=1001, user_text="សុំទោស", model_text="លើកលែងទោសឱ្យមួយដង!")
        hist2 = mem.get_history(1001)
        assert len(hist2) <= 4
        assert hist2[-1]["parts"][0]["text"] == "លើកលែងទោសឱ្យមួយដង!"

        # Clear
        mem.clear(1001)
        assert len(mem.get_history(1001)) == 0
        print("✓ ChatMemory multi-turn history and capping test passed.")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def test_solution_payload_codec():
    print("Testing solution payload encoding/decoding...")
    sample_solution = "## ២៥. គណនាអាំងតេក្រាល $I = \\int_0^{\\frac{\\pi}{4}} \\sin^2 x dx$\n\n$$\\frac{1 - \\cos 2x}{2}$$"
    encoded = encode_solution_payload(sample_solution)
    assert isinstance(encoded, str)
    assert len(encoded) > 0

    decoded = decode_solution_payload(encoded)
    assert decoded == sample_solution
    print("✓ Solution payload codec passed.")


def test_card_splitting():
    print("Testing card splitting for multi-exercise solutions...")
    multi_ex = """**២៥. គណនាអាំងតេក្រាល $I = \\int_0^{\\frac{\\pi}{4}} \\sin^2 x dx$**

$$I = \\frac{\\pi - 2}{8}$$

---

**២៦. គណនាលីមីត $\\lim_{x \\to +\\infty} x$**

ចម្លើយគឺ $+\\infty$

---

**២៧. ដោះស្រាយសមីការ**

$x = 0$
"""
    cards = split_solution_into_cards(multi_ex)
    assert len(cards) == 3
    assert "២៥. គណនាអាំងតេក្រាល" in cards[0]
    assert "២៦. គណនាលីមីត" in cards[1]
    assert "២៧. ដោះស្រាយសមីការ" in cards[2]

    # Test single exercise
    single_ex = "**២៨. រកម៉ូឌុល** $Z = 2\\sqrt{2}$"
    single_cards = split_solution_into_cards(single_ex)
    assert len(single_cards) == 1
    print("✓ Card splitting test passed.")


def test_solution_html_generator():
    print("Testing solution HTML generator...")
    sample_solution = "**២៨. រកម៉ូឌុល** $Z = \\sqrt{2} + i\\sqrt{6}$"
    html = get_solution_html(sample_solution)
    assert "<!DOCTYPE html>" in html
    assert "Kantumruy Pro" in html
    assert "katex.min.js" in html
    assert "katex.renderToString" in html
    assert "#solution-card" in html
    assert "font-size: 21.5px" in html
    assert "math-block-card" in html
    print("✓ Solution HTML generator passed.")

    print("Testing auto_crop_png_card...")
    from PIL import Image
    test_img = Image.new("RGB", (600, 400), (255, 255, 255))
    # Draw a non-white box in middle
    for x in range(100, 300):
        for y in range(100, 200):
            test_img.putpixel((x, y), (15, 23, 42))
    img_byte_arr = io.BytesIO()
    test_img.save(img_byte_arr, format='PNG')
    cropped_bytes = auto_crop_png_card(img_byte_arr.getvalue(), padding=20)
    cropped_img = Image.open(io.BytesIO(cropped_bytes))
    # Cropped width should be around (300-100) + 40 = 240, but clamped to minimum 320
    assert cropped_img.size[0] >= 240
    print("✓ Auto-crop PNG card passed.")


def test_message_chunking():
    print("Testing message chunking...")
    bot = TelegramBot(token="fake_token")
    short_text = "Hello Khmer!"
    chunks = bot._chunk_message(short_text, max_chars=100)
    assert len(chunks) == 1
    assert chunks[0] == short_text

    long_text = "\n".join([f"Line {i}: ដំណោះស្រាយលំហាត់គណិតវិទ្យា" for i in range(100)])
    chunks = bot._chunk_message(long_text, max_chars=200)
    assert len(chunks) > 1
    assert len("\n".join(chunks)) == len(long_text)
    print(f"✓ Message chunking passed (split into {len(chunks)} chunks).")


def test_command_handling_mock():
    print("Testing command handling logic...")
    bot = TelegramBot(token="fake_token")
    captured_messages = []

    bot.send_message = lambda chat_id, text, reply_to_message_id=None: captured_messages.append((chat_id, text))

    # Test /start
    bot.handle_update({
        "message": {
            "chat": {"id": 12345},
            "message_id": 1,
            "text": "/start"
        }
    })
    assert len(captured_messages) == 1
    assert "Google Gemini Flash" in captured_messages[0][1]

    # Test /subjects
    bot.handle_update({
        "message": {
            "chat": {"id": 12345},
            "message_id": 2,
            "text": "/subjects"
        }
    })
    assert len(captured_messages) == 2
    assert "គណិតវិទ្យា" in captured_messages[1][1]
    assert "រូបវិទ្យា" in captured_messages[1][1]
    assert "គីមីវិទ្យា" in captured_messages[1][1]

    # Test /clear
    bot.handle_update({
        "message": {
            "chat": {"id": 12345},
            "message_id": 3,
            "text": "/clear"
        }
    })
    assert len(captured_messages) == 3
    assert "លុបប្រវត្តិការសន្ទនា" in captured_messages[2][1]

    print("✓ Command handling test passed.")


def test_bot_send_photo_and_fallback():
    print("Testing bot conversational text routing and photo rendering...")
    bot = TelegramBot(token="fake_token")
    captured_actions = []
    captured_photos = []
    captured_messages = []

    bot.send_chat_action = lambda chat_id, action: captured_actions.append((chat_id, action))
    bot.send_photo = lambda chat_id, photo_bytes, caption=None, reply_to_message_id=None: captured_photos.append((chat_id, len(photo_bytes), caption)) or True
    bot.send_message = lambda chat_id, text, reply_to_message_id=None: captured_messages.append((chat_id, text)) or True

    # 1. Casual emotional chat (No math formulas) -> Should send directly as TEXT!
    casual_chat = "នែ៎ នឹកតើ! មកបាត់មុខទៅណាទើបឃើញមុខហ្នឹង? ឆឹស!"
    bot._send_rendered_solution_or_text(chat_id=999, answer=casual_chat, message_id=1)
    assert len(captured_photos) == 0  # No photo!
    assert len(captured_messages) == 1
    assert "នែ៎ នឹកតើ!" in captured_messages[0][1]

    # 2. When answer contains academic math -> Should render into PHOTO!
    sample_answer = """**២៥. គណនា $I = \\frac{\\pi-2}{8}$**\n---\n**២៦. គណនា $e^4$**"""
    import bot_core
    original_renderer = bot_core.render_solution_to_png
    bot_core.render_solution_to_png = lambda text: b"\x89PNG\r\n\x1a\nfake_png_data"

    bot._send_rendered_solution_or_text(chat_id=999, answer=sample_answer, message_id=10)
    assert len(captured_photos) == 2
    assert captured_photos[0][0] == 999
    assert "២៥." in captured_photos[0][2]
    assert "២៦." in captured_photos[1][2]

    # 3. When renderer returns None (fallback to text)
    bot_core.render_solution_to_png = lambda text: None
    bot._send_rendered_solution_or_text(chat_id=999, answer=sample_answer, message_id=11)
    assert len(captured_messages) == 2
    assert "២៥." in captured_messages[1][1]

    bot_core.render_solution_to_png = original_renderer
    print("✓ Bot conversational text routing and photo rendering test passed.")


def test_api_handler_solution_route():
    print("Testing api/index.py handler solution GET route...")
    from api.index import handler

    class MockSocket:
        def __init__(self):
            self.data = io.BytesIO()

        def makefile(self, *args, **kwargs):
            return self.data

    class DummyHandler(handler):
        def __init__(self, path):
            self.path = path
            self.headers = {}
            self.wfile = io.BytesIO()
            self.response_code = None
            self.response_headers = {}

        def send_response(self, code):
            self.response_code = code

        def send_header(self, k, v):
            self.response_headers[k] = v

        def end_headers(self):
            pass

    test_payload = encode_solution_payload("## សួស្តី $1+1=2$")
    h = DummyHandler(f"/solution?c={test_payload}")
    h.do_GET()
    assert h.response_code == 200
    assert "text/html" in h.response_headers.get("Content-Type", "")
    html_output = h.wfile.getvalue().decode("utf-8")
    assert "<!DOCTYPE html>" in html_output
    assert "Kantumruy Pro" in html_output

    h_health = DummyHandler("/")
    h_health.do_GET()
    assert h_health.response_code == 200
    assert "application/json" in h_health.response_headers.get("Content-Type", "")

    print("✓ api/index.py handler solution GET route passed.")


def test_math_formatting():
    print("Testing math formatting fallback...")
    raw_latex = r"គណនា $I = \int_0^{\pi/4} \sin^2 x dx$ តាមរូបមន្ត $\frac{1 - \cos 2x}{2}$"
    formatted = format_math_telegram(raw_latex)
    assert "$" not in formatted
    assert r"\frac" not in formatted
    assert r"\sin" not in formatted
    assert r"\cos" not in formatted
    assert "(1 - cos 2x) / (2)" in formatted or "(1 - cos 2x)/2" in formatted
    print("✓ Math formatting fallback test passed.")


def test_voice_service_and_bot_voice_handling():
    print("Testing voice service, clean_text_for_tts, and dual send...")
    from voice_service import detect_language, sanitize_text_for_tts, clean_text_for_tts

    assert detect_language("សួស្តីបង") == "km"
    assert detect_language("Hello, how are you?") == "en"
    assert detect_language("你好") == "zh"
    assert detect_language("こんにちは") == "ja"

    raw = "<b>នែ៎!</b> `សួស្តី` #1 ធ្វើអីហ្នឹង? ឆឹស! 😂❤️ $$x=2$$ √16 = 4 https://google.com"
    clean = clean_text_for_tts(raw)
    assert "*" not in clean
    assert "#" not in clean
    assert "`" not in clean
    assert "<b>" not in clean
    assert "https" not in clean
    assert "នែ៎!" in clean
    assert "ឆឹស!" in clean
    assert "ឫសការ៉េនៃ" in clean
    assert "ស្មើនឹង" in clean

    # Test Bot handling of incoming voice update - Standard casual voice reply
    bot = TelegramBot(token="fake_token")
    captured_actions = []
    captured_voices = []
    captured_messages = []

    bot.send_chat_action = lambda chat_id, action: captured_actions.append((chat_id, action))
    bot.get_file_bytes = lambda file_id: b"fake_ogg_opus_audio"
    bot.send_voice = lambda chat_id, voice_bytes, caption=None, reply_to_message_id=None: captured_voices.append((chat_id, len(voice_bytes))) or True
    bot.send_message = lambda chat_id, text, **kwargs: captured_messages.append((chat_id, text)) or True

    # 1. Casual chat voice turn
    bot.solver.solve = lambda **kwargs: (True, "សួស្តី! ខ្ញុំកំពុងឆ្លើយតបជាសំឡេង។")

    import bot_core
    original_tts = bot_core.text_to_speech
    bot_core.text_to_speech = lambda text: b"fake_mp3_audio_data"

    try:
        bot.handle_update({
            "message": {
                "chat": {"id": 777},
                "message_id": 99,
                "voice": {
                    "file_id": "voice_file_abc123",
                    "duration": 3
                }
            }
        })

        assert "record_voice" in [a[1] for a in captured_actions]
        assert len(captured_voices) == 1
        assert captured_voices[0][0] == 777
        assert captured_voices[0][1] > 0

        # 2. Long academic/exam solution voice turn (Dual Send: HTML text in chat + voice note)
        captured_voices.clear()
        captured_messages.clear()
        academic_answer = (
            "<b>វិញ្ញាសាប្រឡងគ្រូ៖ មាត្រា ៣១ នៃរដ្ឋធម្មនុញ្ញ</b>\n\n"
            "○ ដំណាក់កាលទី ១៖ ព្រះរាជាណាចក្រកម្ពុជា ទទួលស្គាល់ និងគោរពសិទ្ធិមនុស្ស...\n"
            "○ ដំណាក់កាលទី ២៖ ប្រជាពលរដ្ឋខ្មែរមានភាពស្មើគ្នាចំពោះមុខច្បាប់ ដោយគ្មានការរើសអើង...\n"
            "រូបមន្តគណិតវិទ្យា៖ $x = \\frac{-b \\pm \\sqrt{\\Delta}}{2a}$\n\n"
            "ចម្លើយត្រឹមត្រូវគឺ គ. ស្មើភាពគ្នាចំពោះមុខច្បាប់"
        )
        bot.solver.solve = lambda **kwargs: (True, academic_answer)

        bot.handle_update({
            "message": {
                "chat": {"id": 777},
                "message_id": 100,
                "voice": {
                    "file_id": "voice_file_exam",
                    "duration": 5
                }
            }
        })

        # Dual send: Both text message AND voice message are delivered
        assert len(captured_messages) == 1
        assert "វិញ្ញាសាប្រឡងគ្រូ" in captured_messages[0][1]
        assert len(captured_voices) == 1
        assert captured_voices[0][0] == 777

    finally:
        bot_core.text_to_speech = original_tts
    print("✓ Voice service, clean_text_for_tts, and dual send passed.")


def test_video_downloader_detection_and_handling():
    print("Testing video downloader URL detection, extraction routing, and bot fallback flows...")
    from video_service import detect_video_url, extract_video_info

    # 1. Test URL detection for all platforms
    cases = [
        ("https://www.tiktok.com/@creator/video/1234567890", "tiktok"),
        ("https://vt.tiktok.com/ZSjR1yq8b/", "tiktok"),
        ("https://vm.tiktok.com/ZGJHxXXXX/", "tiktok"),
        ("https://www.facebook.com/reel/123456789", "facebook"),
        ("https://fb.watch/mG21x8z/", "facebook"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube"),
        ("https://youtube.com/shorts/5xX79_H1L9w", "youtube"),
        ("https://youtu.be/dQw4w9WgXcQ", "youtube"),
        ("https://www.capcut.com/t/Zs82X9vYk/", "capcut"),
        ("https://www.capcut.com/template-detail/7123456789", "capcut"),
        ("https://www.pinterest.com/pin/1140958943123847847/", "pinterest"),
        ("https://pin.it/7a8b9c", "pinterest"),
        ("គណនាលីមីត lim_{x -> 0} sin(x)/x", None),
    ]

    for text, expected in cases:
        det = detect_video_url(text)
        actual = det[1] if det else None
        assert actual == expected, f"Expected {expected} for {text}, got {actual}"

    # 2. Test Bot handling of Video Update - Step 1: Direct URL stream
    bot = TelegramBot(token="fake_token")
    captured_actions = []
    captured_videos = []
    captured_messages = []

    bot.send_chat_action = lambda chat_id, action: captured_actions.append((chat_id, action))
    bot.send_video = lambda chat_id, video, **kwargs: captured_videos.append((chat_id, video, kwargs)) or True
    bot.send_message = lambda chat_id, text, **kwargs: captured_messages.append((chat_id, text, kwargs)) or True

    import bot_core
    original_extract = bot_core.extract_video_info
    original_buffer = bot_core.fetch_video_buffer

    try:
        # Mock successful extraction
        bot_core.extract_video_info = lambda url, platform: {
            "success": True,
            "direct_url": "https://cdn.tikwm.com/video/sample_hd.mp4",
            "title": "Amazing Khmer Dance",
            "author": "Sreypov Dance",
            "platform": "TikTok",
            "platform_code": "tiktok",
            "quality": "HD (No Watermark)"
        }

        bot.handle_update({
            "message": {
                "chat": {"id": 888},
                "message_id": 101,
                "text": "Check this video https://vt.tiktok.com/ZSjR1yq8b/ please"
            }
        })

        # Verify upload_video chat action was dispatched
        assert ("upload_video" in [a[1] for a in captured_actions])

        # Verify send_video was called with direct streaming URL (Step 1)
        assert len(captured_videos) == 1
        chat_id_sent, video_payload, extra_kwargs = captured_videos[0]
        assert chat_id_sent == 888
        assert video_payload == "https://cdn.tikwm.com/video/sample_hd.mp4"
        assert "Amazing Khmer Dance" in extra_kwargs.get("caption", "")
        assert "TikTok" in extra_kwargs.get("caption", "")
        assert "គ្មាន Watermark" in extra_kwargs.get("caption", "")

        # 3. Test Bot handling - Step 2: Fallback to memory buffer when direct URL is rejected
        captured_videos.clear()
        captured_messages.clear()

        # Step 1 fails, Step 2 succeeds
        def mock_send_video(chat_id, video, **kwargs):
            if isinstance(video, str):
                return False  # Direct URL fails (e.g. hotlink restriction)
            return True       # Buffer upload succeeds

        bot.send_video = mock_send_video
        bot_core.fetch_video_buffer = lambda *args, **kwargs: (b"fake_mp4_bytes_in_ram", 15000000)

        bot.handle_update({
            "message": {
                "chat": {"id": 888},
                "message_id": 102,
                "text": "https://www.facebook.com/reel/123456789"
            }
        })

        # 4. Test Bot handling - Step 3: Inline Keyboard fallback when file > 50MB
        captured_videos.clear()
        captured_messages.clear()

        # Step 1 fails, Step 2 returns (None, 65000000) because size > 50MB
        bot.send_video = lambda chat_id, video, **kwargs: False
        bot_core.fetch_video_buffer = lambda *args, **kwargs: (None, 65 * 1024 * 1024)

        bot.handle_update({
            "message": {
                "chat": {"id": 888},
                "message_id": 103,
                "text": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
            }
        })

        assert len(captured_messages) == 1
        msg_chat, msg_text, msg_kwargs = captured_messages[0]
        assert msg_chat == 888
        assert "50MB" in msg_text
        reply_markup = msg_kwargs.get("reply_markup", {})
        inline_kb = reply_markup.get("inline_keyboard", [[]])
        assert len(inline_kb) > 0
        assert "ទាញយកវីដេអូផ្ទាល់" in inline_kb[0][0]["text"]
        assert inline_kb[0][0]["url"] == "https://cdn.tikwm.com/video/sample_hd.mp4"

    finally:
        bot_core.extract_video_info = original_extract
        bot_core.fetch_video_buffer = original_buffer

    print("✓ Video downloader detection, extraction routing, and 3-step fallback test passed.")


def test_clean_unwanted_thai():
    print("Testing clean_unwanted_thai for zero Thai text in Telegram...")
    from video_service import clean_unwanted_thai
    assert clean_unwanted_thai("សួស្តីបង ค่า ធ្វើអីហ្នឹង ครับ") == "សួស្តីបង ធ្វើអីហ្នឹង"
    assert clean_unwanted_thai("អុីវា ស្រឡាញ់រាប់ឆ្មាំได้ត្រឹមសង្សារ ! Eva") == "អុីវា ស្រឡាញ់រាប់ឆ្មាំត្រឹមសង្សារ ! Eva"
    assert clean_unwanted_thai("លំហាត់គណិតវិទ្យាទី ១") == "លំហាត់គណិតវិទ្យាទី ១"
    assert clean_unwanted_thai("Hello World 123") == "Hello World 123"
    print("✓ clean_unwanted_thai passed.")


def test_capcut_detection_and_extraction():
    print("Testing CapCut URL detection and SSR extraction...")
    from video_service import detect_video_url, extract_capcut_video
    from unittest.mock import patch, MagicMock

    # 1. Test URL detection across all CapCut share formats
    samples = [
        ("https://www.capcut.com/template-detail/7156421419591634182", "capcut"),
        ("https://www.capcut.com/t/Zs82X9vYk/", "capcut"),
        ("I found this amazing template in CapCut. Tap the link to try it! https://www.capcut.com/t/Zs82X9vYk/", "capcut"),
        ("https://mobile.capcutshare.com/s/Zs82X9vYk", "capcut"),
        ("https://www.capcut.net/template-detail/12345", "capcut"),
    ]

    for text, expected_platform in samples:
        res = detect_video_url(text)
        assert res is not None, f"Failed to detect CapCut in: {text}"
        url, platform = res
        assert platform == expected_platform
        assert "capcut" in url

    # 2. Test Primary True Zero-Watermark HD extraction via Clipto API
    mock_clipto_capcut = MagicMock()
    mock_clipto_capcut.status_code = 200
    mock_clipto_capcut.json.return_value = {
        "success": True,
        "source": "capcut",
        "title": "មេឃភ្លៀងលើវាលស្រែ ค่า",
        "author": "Khmer Edit ครับ",
        "thumbnail": "https://p16-capcut-sign-sg.ibyteimg.com/cover.jpg",
        "medias": [
            {
                "url": "https://v16-vod.capcutvod.com/abc/video/tos/alisg/tos-alisg-ve-8fe9aq-sg/wm.mp4",
                "quality": "watermark",
                "extension": "mp4",
                "type": "video"
            },
            {
                "url": "https://v16-vod.capcutvod.com/xyz/video/tos/alisg/tos-alisg-v-643f9f/clean_hd.mp4",
                "quality": "hd_no_watermark",
                "extension": "mp4",
                "type": "video"
            },
            {
                "url": "https://v16-vod.capcutvod.com/def/video/tos/alisg/tos-alisg-ve-8fe9aq-sg/sd.mp4",
                "quality": "no_watermark",
                "extension": "mp4",
                "type": "video"
            }
        ]
    }
    with patch("requests.post", return_value=mock_clipto_capcut):
        info_hd = extract_capcut_video("https://www.capcut.com/template-detail/7706755808859606290")
        assert info_hd is not None and info_hd["success"] is True
        assert info_hd["direct_url"] == "https://v16-vod.capcutvod.com/xyz/video/tos/alisg/tos-alisg-v-643f9f/clean_hd.mp4"
        assert info_hd["title"] == "មេឃភ្លៀងលើវាលស្រែ"
        assert info_hd["author"] == "Khmer Edit"
        assert "No Watermark" in info_hd["quality"]

    # 3. Test SSR __MODERN_ROUTER_DATA__ fallback mock (when Clipto is unavailable)
    mock_html = """
    <html>
      <head><title>CapCut</title></head>
      <body>
        <script id="__MODERN_ROUTER_DATA__" type="application/json">
        {
          "loaderData": {
            "$": {
              "templateDetail": {
                "title": "Sad Mood Beat ค่า",
                "videoUrl": "https://v16-vod.capcutvod.com/sample_hd.mp4",
                "videoHeight": 1080,
                "videoWidth": 1920,
                "author": {"name": "Nang Springer ครับ"}
              }
            }
          }
        }
        </script>
      </body>
    </html>
    """
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = mock_html

    with patch("video_service._try_clipto_capcut", return_value=None), \
         patch("requests.Session.get", return_value=mock_resp):
        info = extract_capcut_video("https://www.capcut.com/template-detail/7156421419591634182")
        assert info is not None
        assert info["success"] is True
        assert info["direct_url"] == "https://v16-vod.capcutvod.com/sample_hd.mp4"
        # Thai characters must be stripped
        assert info["title"] == "Sad Mood Beat"
        assert info["author"] == "Nang Springer"
        assert "1080p HD" in info["quality"]

    print("✓ CapCut URL detection, Zero-Watermark HD extraction, and SSR fallback passed.")


def test_search_grounding_and_persistent_memory():
    print("Testing Google Search Grounding tool payload and persistent memory sync...")
    solver = GeminiSolver(api_key="test_api_key", model="gemini-3.1-flash-lite")
    assert solver.primary_model == "gemini-3.1-flash-lite"
    assert "gemini-3.1-flash-lite" in solver.candidate_models
    assert "gemini-3.5-flash-lite" in solver.candidate_models
    assert "gemini-flash-lite-latest" in solver.candidate_models

    # Verify that deprecated 404 models map to gemini-3.1-flash-lite
    legacy_solver = GeminiSolver(api_key="test_api_key", model="gemini-1.5-flash-8b")
    assert legacy_solver.primary_model == "gemini-3.1-flash-lite"

    # Verify ChatMemory remote KV sync mocks
    from unittest.mock import patch, MagicMock
    mem = ChatMemory(max_messages=10)
    mem.kv_url = "https://test-kv.upstash.io"
    mem.kv_token = "fake_kv_token"

    mock_kv_resp = MagicMock()
    mock_kv_resp.status_code = 200
    mock_kv_resp.json.return_value = {
        "result": json.dumps([
            {"role": "user", "parts": [{"text": "មាត្រា ៣១ ចែងពីអ្វី?"}]},
            {"role": "model", "parts": [{"text": "ចែងអំពីសិទ្ធិស្មើគ្នានៃប្រជាពលរដ្ឋខ្មែរ"}]}
        ])
    }

    test_chat_id = 88888
    mem.clear(test_chat_id)

    with patch("requests.get", return_value=mock_kv_resp), patch("requests.post") as mock_post:
        history = mem.get_history(test_chat_id)
        assert len(history) == 2
        assert "មាត្រា ៣១" in history[0]["parts"][0]["text"]

        # Add turn and verify remote set
        mem.add_turn(test_chat_id, "តើពិតមែនទេ?", "ពិតប្រាកដណាស់!")
        assert mock_post.called

    print("✓ Google Search Grounding and persistent memory sync passed.")


def test_cambodia_datetime_and_astrology_instructions():
    print("Testing Cambodia dynamic datetime and astrology/folklore system instructions...")
    from gemini_solver import get_cambodia_now, get_cambodia_datetime_context, SYSTEM_INSTRUCTION
    from unittest.mock import patch, MagicMock

    # 1. Test Cambodia Date and Time
    now = get_cambodia_now()
    assert now is not None
    ctx = get_cambodia_datetime_context()
    assert "Asia/Phnom_Penh" in ctx
    assert "UTC+7" in ctx
    assert str(now.year) in ctx

    # 2. Test 4 capability groups in SYSTEM_INSTRUCTION
    assert "ក្បួនហោរាសាស្ត្រ និងទស្សន៍ទាយ" in SYSTEM_INSTRUCTION
    assert "កាត់យល់សប្តិ" in SYSTEM_INSTRUCTION
    assert "មើលក្បួនអាយុ" in SYSTEM_INSTRUCTION
    assert "មើលជើងលេខប្រចាំថ្ងៃ" in SYSTEM_INSTRUCTION

    assert "ក្បួនដោះស្រាយបញ្ហា" in SYSTEM_INSTRUCTION

    assert "អក្សរសិល្ប៍ និងល្បែងប្រាជ្ញា" in SYSTEM_INSTRUCTION
    assert "ពាក្យបណ្ដៅខ្មែរ" in SYSTEM_INSTRUCTION
    assert "ពាក្យសុភាសិត ខ្មែរ អង់គ្លេស និងចិន" in SYSTEM_INSTRUCTION
    assert "ពាក្យគន្លាស់កាត់" in SYSTEM_INSTRUCTION
    assert "ក្លាផាច់" in SYSTEM_INSTRUCTION  # spoonerism sample: កាច់ផ្កា -> ក្លាផាច់

    assert "សិល្បៈតែងនិពន្ធ និងកម្សាន្ត" in SYSTEM_INSTRUCTION
    assert "តែងកំណាព្យខ្មែរ" in SYSTEM_INSTRUCTION
    assert "និទានរឿង" in SYSTEM_INSTRUCTION
    assert "ច្រៀងចម្រៀង" in SYSTEM_INSTRUCTION

    # 3. Test dynamic instruction injection in GeminiSolver.solve payload
    solver = GeminiSolver(api_key="fake_key", model="gemini-3.1-flash-lite")
    with patch("requests.post") as mock_post:
        mock_post.return_value.status_code = 200
        mock_post.return_value.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "រាសីថ្ងៃនេះល្អណាស់!"}]}}]
        }
        ok, res = solver.solve("មើលជើងលេខថ្ងៃនេះ", chat_id=12345)
        assert ok is True
        assert mock_post.called
        sent_payload = mock_post.call_args[1]["json"]
        sys_text = sent_payload["systemInstruction"]["parts"][0]["text"]
        assert "Asia/Phnom_Penh" in sys_text
        assert "កាលបរិច្ឆេទ និងម៉ោងជាក់ស្ដែងនៅកម្ពុជា" in sys_text

    print("✓ Cambodia dynamic datetime and astrology/folklore system instructions passed.")


def test_expressive_tts_and_music_notes():
    print("Testing Expressive Edge TTS (tempo -8% and music note stripping)...")
    from voice_service import clean_text_for_tts, is_expressive_mode, text_to_speech_async
    import asyncio
    from unittest.mock import patch, MagicMock

    # 1. Test clean_text_for_tts strips musical notes and emojis
    raw_song = "🎶 ស្រឡាញ់ស្រីខ្មៅ មិនខ្វល់ពីអ្នកណា 🎵🎤 ព្រោះចិត្តស្មោះត្រង់ 🎼"
    clean_song = clean_text_for_tts(raw_song)
    assert "🎶" not in clean_song
    assert "🎵" not in clean_song
    assert "🎤" not in clean_song
    assert "🎼" not in clean_song
    assert "ស្រឡាញ់ស្រីខ្មៅ មិនខ្វល់ពីអ្នកណា ព្រោះចិត្តស្មោះត្រង់" in clean_song

    # 2. Test is_expressive_mode detection
    assert is_expressive_mode("សូមនិទានរឿងព្រេងខ្មែរឱ្យស្តាប់") is True
    assert is_expressive_mode("សូត្រកំណាព្យបទពាក្យ៧") is True
    assert is_expressive_mode("🎶 ច្រៀងមួយបទមក 🎶") is True
    assert is_expressive_mode("គណនាអាំងតេក្រាលពី ០ ទៅ ១") is False

    # 3. Mock edge_tts to verify rate='-8%' on expressive mode
    mock_comm = MagicMock()
    async def mock_stream():
        yield {"type": "audio", "data": b"mock_expressive_audio"}
    mock_comm.stream = mock_stream

    with patch("edge_tts.Communicate", return_value=mock_comm) as mock_edge:
        audio = asyncio.run(text_to_speech_async("🎶 និទានរឿងព្រេងមួយ 🎶"))
        assert audio == b"mock_expressive_audio"
        assert mock_edge.called
        call_kwargs = mock_edge.call_args[1]
        assert call_kwargs.get("rate") == "-8%"

    with patch("edge_tts.Communicate", return_value=mock_comm) as mock_edge_chat:
        audio2 = asyncio.run(text_to_speech_async("សួស្តីបង សុខសប្បាយទេ?"))
        assert audio2 == b"mock_expressive_audio"
        call_kwargs2 = mock_edge_chat.call_args[1]
        assert call_kwargs2.get("rate") == "+0%"

    print("✓ Expressive Edge TTS (tempo -8% and music note stripping) passed.")


def test_app_builder_live_preview_and_code_export():
    print("Testing Full-Stack App Builder, Live Mini App Preview (/api/preview/<id>), and Portable Code Export...")
    import re
    import tempfile
    import zipfile
    from unittest.mock import patch, MagicMock
    from preview_service import (
        PreviewStore,
        is_code_or_app_request,
        extract_code_blocks,
        find_previewable_html,
        inject_telegram_webapp_script,
        package_code_export,
        compute_preview_signature,
        TELEGRAM_WEBAPP_SCRIPT_URL,
    )
    from gemini_solver import clean_unwanted_thai as solver_clean_thai

    # 1. Test request detection (Khmer, English, raw code, and non-code questions)
    assert is_code_or_app_request("សូមបង្កើតកម្មវិធីគណនា (Calculator) ស្អាតមួយ") is True
    assert is_code_or_app_request("ជួយបង្កើតហ្គេម Snake មួយឱ្យខ្ញុំលេង") is True
    assert is_code_or_app_request("Build a modern todo web app") is True
    assert is_code_or_app_request("ជួយកែកូដនេះផង:\n```python\ndef add(a, b):\n    return a - b\n```") is True
    assert is_code_or_app_request("សួស្តី សុខសប្បាយទេ?") is False
    assert is_code_or_app_request("គណនាអាំងតេក្រាលពី 0 ដល់ pi/4 នៃ sin^2(x)") is False

    # 2. Verify clean_unwanted_thai preserves Python indentation inside code blocks
    py_with_thai = "នេះជាកូដ สวัสดี៖\n```python\ndef hello():\n    print('សួស្តី')\n```"
    cleaned_py = solver_clean_thai(py_with_thai)
    assert "สวัสดี" not in cleaned_py
    assert "    print('សួស្តី')" in cleaned_py

    # 3. Test code extraction, Telegram WebApp SDK injection, and zip/html packaging
    sample_reply = (
        "នេះជាកម្មវិធីគណនាដ៏ស្អាតមួយសម្រាប់អ្នក!\n\n"
        "```html\n"
        "<!DOCTYPE html>\n"
        "<html lang=\"km\">\n"
        "<head><title>ម៉ាស៊ីនគិតលេខ</title><style>body{background:#111;color:#fff;}</style></head>\n"
        "<body><h1>ម៉ាស៊ីនគិតលេខ</h1><script>console.log('ready');</script></body>\n"
        "</html>\n"
        "```\n"
    )
    blocks, summary = extract_code_blocks(sample_reply)
    assert len(blocks) == 1
    assert blocks[0]["is_html"] is True
    assert "កម្មវិធីគណនា" in summary

    raw_html = find_previewable_html(blocks)
    assert raw_html is not None
    ready_html = inject_telegram_webapp_script(raw_html)
    assert TELEGRAM_WEBAPP_SCRIPT_URL in ready_html
    assert "Telegram.WebApp.ready()" in ready_html

    fname, fbytes, fmime = package_code_export(blocks, "app_12345", preview_html=ready_html)
    assert fname == "app_12345.html"
    assert fmime == "text/html"
    assert TELEGRAM_WEBAPP_SCRIPT_URL.encode("utf-8") in fbytes

    # Multi-file packaging -> in-memory .zip
    multi_blocks, _ = extract_code_blocks(
        "```html\n<!DOCTYPE html><html><head><title>Demo</title></head><body>Hi</body></html>\n```\n"
        "```python\n# backend\ndef run():\n    return True\n```\n"
    )
    zname, zbytes, zmime = package_code_export(multi_blocks, "app_multi", preview_html=ready_html)
    assert zname.endswith(".zip")
    assert zmime == "application/zip"
    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
        names = zf.namelist()
        assert "index.html" in names
        assert "main.py" in names
        assert "README.txt" in names

    # 4. Test PreviewStore save/get + TelegramBot end-to-end flow + api/index.py /api/preview/<id>
    with tempfile.TemporaryDirectory() as tmp_dir:
        bot = TelegramBot(token="test_bot_token_123")
        bot.preview_store = PreviewStore(storage_dir=tmp_dir)

        captured_docs = []
        captured_msgs = []
        bot.send_chat_action = lambda cid, act: None
        bot.send_document = lambda **kwargs: (captured_docs.append(kwargs) or "BQACAgIAAxkFAKE_FILE_ID")
        bot.send_message = lambda cid, text, **kwargs: (captured_msgs.append((cid, text, kwargs)) or True)
        bot.solver.solve = lambda **kwargs: (True, sample_reply)

        bot.handle_update({
            "message": {
                "chat": {"id": 555},
                "message_id": 77,
                "text": "សូមបង្កើតកម្មវិធីគណនាស្អាតមួយ"
            }
        })

        # Verify sendDocument was called with .html file
        assert len(captured_docs) == 1
        assert captured_docs[0]["filename"].endswith(".html")
        assert b"telegram-web-app.js" in captured_docs[0]["file_bytes"]

        # Verify sendMessage was called with web_app Inline Keyboard button
        assert len(captured_msgs) == 1
        _, msg_text, msg_kwargs = captured_msgs[0]
        assert "ម៉ាស៊ីនគិតលេខ" in msg_text
        kb = msg_kwargs["reply_markup"]["inline_keyboard"]
        assert kb[0][0]["text"] == "🚀 Preview កម្មវិធីផ្ទាល់"
        web_app_url = kb[0][0]["web_app"]["url"]
        assert "/api/preview/app_" in web_app_url

        # Test api/index.py GET /api/preview/<id> route
        import api.index as api_index
        app_id_match = web_app_url.split("/api/preview/")[1].split("?")[0]

        class MockHandler(api_index.handler):
            def __init__(self, path):
                self.path = path
                self.headers = {}
                self.status_code = None
                self.resp_headers = {}
                self.wfile = io.BytesIO()
            def send_response(self, code):
                self.status_code = code
            def send_header(self, k, v):
                self.resp_headers[k] = v
            def end_headers(self):
                pass

        with patch.object(api_index, "PreviewStore", return_value=PreviewStore(storage_dir=tmp_dir)):
            h_ok = MockHandler(f"/api/preview/{app_id_match}")
            h_ok.do_GET()
            assert h_ok.status_code == 200
            assert "text/html" in h_ok.resp_headers.get("Content-Type", "")
            body_html = h_ok.wfile.getvalue().decode("utf-8")
            assert TELEGRAM_WEBAPP_SCRIPT_URL in body_html
            assert "ម៉ាស៊ីនគិតលេខ" in body_html

            # Also test Vercel rewritten query format (?route=preview&id=...)
            h_rw = MockHandler(f"/api/index?route=preview&id={app_id_match}")
            h_rw.do_GET()
            assert h_rw.status_code == 200

            # Test 404 for nonexistent preview ID
            h_404 = MockHandler("/api/preview/app_doesnotexist")
            h_404.do_GET()
            assert h_404.status_code == 404
            assert TELEGRAM_WEBAPP_SCRIPT_URL in h_404.wfile.getvalue().decode("utf-8")

        # 5. Test uploaded code document (.py) flow
        captured_docs.clear()
        captured_msgs.clear()
        bot.get_file_bytes = lambda fid: b"def add(a, b):\n    return a - b\n"
        bot.solver.solve = lambda **kwargs: (
            True,
            "ខ្ញុំបានកែកំហុសបូកលេខរួចហើយ!\n```python\n# អនុគមន៍បូកលេខ\ndef add(a, b):\n    return a + b\n```"
        )
        bot.handle_update({
            "message": {
                "chat": {"id": 555},
                "message_id": 78,
                "caption": "ជួយកែកូដនេះផង",
                "document": {
                    "file_id": "doc_py_123",
                    "file_name": "calc.py",
                    "file_size": 120
                }
            }
        })
        assert len(captured_docs) == 1
        assert captured_docs[0]["filename"].endswith(".py")
        assert b"return a + b" in captured_docs[0]["file_bytes"]
        assert len(captured_msgs) == 1

    print("✓ Full-Stack App Builder, Live Mini App Preview, and Portable Code Export passed.")


def test_self_evolving_personality_and_daily_learning():
    print("Testing Self-Evolving Personality, Firestore/KV storage, Auto-Reflection Engine, and System Prompt injection...")
    import re
    import tempfile
    from unittest.mock import patch, MagicMock
    from persona_service import (
        EvolvingPersonaStore,
        AutoReflectionEngine,
        should_trigger_reflection,
        is_significant_conversation,
        format_persona_for_system_prompt,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        store_file = os.path.join(tmp_dir, "personas.json")
        store = EvolvingPersonaStore(storage_path=store_file)

        # 1. Verify default schema and 5-message trigger rule
        chat_id = 77701
        p = store.get_persona(chat_id)
        assert p["relationship_level"] == 1
        assert p["mood"] == "សប្បាយ"
        assert p["learned_vocabulary"] == []
        assert p["user_habits"] == []
        assert p["user_preferences"] == []
        assert p["evolution_notes"] == []

        for i in range(1, 5):
            p = store.increment_message_count(chat_id)
            assert should_trigger_reflection(p, "សួស្តី") is False

        # On 5th message -> triggers Auto-Reflection!
        p = store.increment_message_count(chat_id)
        assert p["message_count"] == 5
        assert should_trigger_reflection(p, "សួស្តី") is True

        # Significant conversation early trigger (delta >= 2)
        p_sig = dict(p)
        p_sig["message_count"] = 7
        p_sig["last_reflected_count"] = 5
        assert is_significant_conversation("ចាំទុកផង ខ្ញុំចូលចិត្តផឹកកាហ្វេទឹកដោះគោរាល់ព្រឹក") is True
        assert should_trigger_reflection(p_sig, "ចាំទុកផង ខ្ញុំចូលចិត្តផឹកកាហ្វេទឹកដោះគោរាល់ព្រឹក") is True

        # 2. Test AutoReflectionEngine calling gemini-2.5-flash & merging JSON (with Thai stripping)
        mock_reflection_json = json.dumps({
            "new_vocabulary": ["អេមស្នេហ៍", "សាហាវណាស់ ค่า"],
            "mood": "កក់ក្ដៅ",
            "relationship_delta": 1,
            "new_habits": ["ផឹកកាហ្វេទឹកដោះគោរាល់ព្រឹក"],
            "new_preferences": ["ចូលចិត្តសរសេរកូដ និងស្ដាប់ចម្រៀងសេដ"],
            "new_evolution_note": "អ្នកប្រើប្រាស់ចូលចិត្តការនិយាយលេងសើចបែបស្និទ្ធស្នាល"
        }, ensure_ascii=False)

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": mock_reflection_json}]}}]
        }

        engine = AutoReflectionEngine(store=store, api_key="fake_key")
        sample_history = [
            {"role": "user", "parts": [{"text": "អេមស្នេហ៍ណាស់ ព្រឹកនេះខ្ញុំផឹកកាហ្វេទឹកដោះគោ"}]},
            {"role": "model", "parts": [{"text": "ហ្នឹងហើយ! កាហ្វេព្រឹកឆ្ងាញ់ណាស់ណា៎!"}]}
        ]

        with patch("requests.post", return_value=mock_resp) as mock_post:
            updated = engine.reflect_and_update(chat_id, sample_history)
            assert updated is not None
            assert mock_post.called
            called_url = mock_post.call_args[0][0]
            assert "gemini-2.5-flash" in called_url
            assert "អេមស្នេហ៍" in updated["learned_vocabulary"]
            # Thai characters must be stripped
            assert all("ค่า" not in v for v in updated["learned_vocabulary"])
            assert updated["relationship_level"] == 2
            assert updated["mood"] == "កក់ក្ដៅ"
            assert "ផឹកកាហ្វេទឹកដោះគោរាល់ព្រឹក" in updated["user_habits"]
            assert any("សរសេរកូដ" in pref for pref in updated["user_preferences"])
            assert len(updated["evolution_notes"]) == 1
            assert updated["last_reflected_count"] == 5

        # 3. Test System Prompt injection inside GeminiSolver.solve()
        solver = GeminiSolver(api_key="fake_key", model="gemini-3.1-flash-lite")
        solver.persona_store = store
        solver.reflection_engine = engine

        mock_reply = MagicMock()
        mock_reply.status_code = 200
        mock_reply.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "អេមស្នេហ៍តើ! ព្រឹកនេះផឹកកាហ្វេហើយនៅ?"}]}}]
        }

        with patch("requests.post", return_value=mock_reply) as mock_solve_post:
            ok, reply = solver.solve("សួស្តីព្រឹកនេះ", chat_id=chat_id)
            assert ok is True
            sent_payload = mock_solve_post.call_args[1]["json"]
            sys_text = sent_payload["systemInstruction"]["parts"][0]["text"]
            assert "SELF-EVOLVING PERSONA" in sys_text
            assert "អេមស្នេហ៍" in sys_text
            assert "ផឹកកាហ្វេទឹកដោះគោរាល់ព្រឹក" in sys_text
            assert "Asia/Phnom_Penh" in sys_text

        # 4. Test Firebase Firestore & Vercel KV remote sync calls
        remote_store = EvolvingPersonaStore(storage_path=os.path.join(tmp_dir, "remote_p.json"))
        remote_store.kv_url = "https://mock-kv.upstash.io"
        remote_store.kv_token = "mock_token"
        remote_store.firebase_project = "mock-firebase-proj"
        with patch("requests.post") as mock_kv_post, patch("requests.patch") as mock_fs_patch:
            mock_kv_post.return_value.status_code = 200
            mock_fs_patch.return_value.status_code = 200
            remote_store.save_persona(99901, updated)
            assert mock_kv_post.called
            assert "evolving_persona:99901" in mock_kv_post.call_args[0][0]
            assert mock_fs_patch.called
            assert "evolving_personas/99901" in mock_fs_patch.call_args[0][0]

        # 5. Test /persona command in TelegramBot
        bot = TelegramBot(token="fake_token")
        bot.solver.persona_store = store
        captured_msgs = []
        bot.send_message = lambda cid, text, **kwargs: (captured_msgs.append((cid, text, kwargs)) or True)
        bot.handle_update({
            "message": {
                "chat": {"id": chat_id},
                "message_id": 99,
                "text": "/persona"
            }
        })
        assert len(captured_msgs) == 1
        assert "Self-Evolving Persona" in captured_msgs[0][1]
        assert "អេមស្នេហ៍" in captured_msgs[0][1]

    print("✓ Self-Evolving Personality & Daily Learning passed.")


def test_ai_image_and_veo_video_generator():
    print("Testing AI Image Generator (gemini-2.5-flash-image/Imagen) & Veo Video Generator (Text/Image-to-Video)...")
    import base64
    from unittest.mock import patch, MagicMock
    from media_gen_service import (
        parse_image_intent,
        parse_video_intent,
        detect_aspect_ratio,
        enhance_media_prompt,
        generate_ai_image,
        generate_ai_video,
    )

    # 1. Verify Command & Natural Intent parsing
    assert parse_image_intent("/img ប្រាសាទអង្គរវត្តពេលថ្ងៃលិច") == "ប្រាសាទអង្គរវត្តពេលថ្ងៃលិច"
    assert parse_image_intent("បង្កើតរូបភាព ឆ្មាពាក់វ៉ែនតាខ្មៅ") == "ឆ្មាពាក់វ៉ែនតាខ្មៅ"
    assert parse_image_intent("គូររូប ភ្នំពេញពេលយប់ 16:9") == "ភ្នំពេញពេលយប់ 16:9"
    assert parse_image_intent("សួស្តី សុខសប្បាយទេ?") is None

    assert parse_video_intent("/video នាគមាសហោះលើភ្នំ 9:16") == "នាគមាសហោះលើភ្នំ 9:16"
    assert parse_video_intent("បង្កើតវីដេអូ ថ្ងៃរះលើសមុទ្រ") == "ថ្ងៃរះលើសមុទ្រ"
    assert parse_video_intent("ធ្វើវីដេអូ រូបនេះឱ្យមានចលនា") == "រូបនេះឱ្យមានចលនា"
    assert parse_video_intent("គណនាលីមីត x -> 0") is None

    assert detect_aspect_ratio("នាគហោះ 9:16 បញ្ឈរ", default="16:9") == "9:16"
    assert detect_aspect_ratio("sunset landscape 16:9", default="1:1") == "16:9"

    # 2. Verify Auto Prompt Enhancer uses gemini-2.5-flash
    mock_enh = MagicMock()
    mock_enh.status_code = 200
    mock_enh.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "Cinematic sunset over Angkor Wat, realistic golden lighting, 4k high resolution"}]}}]
    }
    with patch("requests.post", return_value=mock_enh) as mock_post:
        en = enhance_media_prompt("ប្រាសាទអង្គរវត្តពេលថ្ងៃលិច", media_type="image", api_key="fake_key")
        assert "Angkor Wat" in en
        assert "gemini-2.5-flash" in mock_post.call_args[0][0]

    # 3. Verify 100% Free Pollinations Primary Image Generation + Gemini Fallback
    fake_jpg_bytes = b"\xff\xd8\xff\xe0" + b"FAKE_POLLINATIONS_IMAGE" * 100
    mock_poll_img = MagicMock()
    mock_poll_img.status_code = 200
    mock_poll_img.headers = {"Content-Type": "image/jpeg"}
    mock_poll_img.content = fake_jpg_bytes
    with patch("media_gen_service.enhance_media_prompt", return_value="Cinematic Angkor Wat sunset"), \
         patch("requests.get", return_value=mock_poll_img) as mock_poll_get:
        ok, img_bytes, enh, model_used = generate_ai_image("ប្រាសាទអង្គរវត្ត", api_key="fake_key")
        assert ok is True
        assert img_bytes == fake_jpg_bytes
        assert "Pollinations" in model_used
        called_url = mock_poll_get.call_args[0][0]
        assert "image.pollinations.ai/prompt/" in called_url
        assert "nologo=true" in called_url

    # 3b. Verify Gemini Image fallback when Pollinations returns None
    fake_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nFAKE_AI_IMAGE_BYTES").decode("ascii")
    mock_img_resp = MagicMock()
    mock_img_resp.status_code = 200
    mock_img_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": fake_png_b64}}]}}]
    }
    with patch("media_gen_service.enhance_media_prompt", return_value="Cinematic Angkor Wat sunset"), \
         patch("media_gen_service.fetch_pollinations_image_bytes", return_value=None), \
         patch("requests.post", return_value=mock_img_resp) as mock_img_post:
        ok, img_bytes, enh, model_used = generate_ai_image("ប្រាសាទអង្គរវត្ត", api_key="fake_key")
        assert ok is True
        assert img_bytes == b"\x89PNG\r\n\x1a\nFAKE_AI_IMAGE_BYTES"
        assert model_used == "gemini-2.5-flash-image"
        sent_body = mock_img_post.call_args[1]["json"]
        assert "IMAGE" in sent_body["generationConfig"]["responseModalities"]

    # 4. Verify Veo Video Generation (Image-to-Video + Polling + MP4 memory buffer)
    mock_start = MagicMock()
    mock_start.status_code = 200
    mock_start.json.return_value = {"name": "models/veo-2.0-generate-001/operations/op_xyz123"}

    mock_poll_pending = MagicMock()
    mock_poll_pending.status_code = 200
    mock_poll_pending.json.return_value = {"done": False}

    mock_poll_done = MagicMock()
    mock_poll_done.status_code = 200
    mock_poll_done.json.return_value = {
        "done": True,
        "response": {
            "generateVideoResponse": {
                "generatedSamples": [
                    {"video": {"uri": "https://generativelanguage.googleapis.com/v1beta/files/vid123:download?alt=media"}}
                ]
            }
        }
    }

    mock_mp4_dl = MagicMock()
    mock_mp4_dl.status_code = 200
    mock_mp4_dl.content = b"\x00\x00\x00\x18ftypmp42FAKE_VEO_VIDEO"

    with patch("media_gen_service.enhance_media_prompt", return_value="Cinematic dragon flying over misty mountains"), \
         patch("requests.post", return_value=mock_start) as mock_veo_post, \
         patch("requests.get", side_effect=[mock_poll_pending, mock_poll_done, mock_mp4_dl]):
        ok, vid_bytes, enh, model_used = generate_ai_video(
            prompt="នាគហោះលើភ្នំ 9:16",
            api_key="fake_key",
            image_bytes=b"FAKE_REF_JPEG",
            duration_seconds=8,
            poll_interval=0.01,
            max_wait_seconds=5.0
        )
        assert ok is True
        assert vid_bytes == b"\x00\x00\x00\x18ftypmp42FAKE_VEO_VIDEO"
        assert model_used == "veo-2.0-generate-001"
        veo_payload = mock_veo_post.call_args[1]["json"]
        assert veo_payload["parameters"]["durationSeconds"] == 8
        assert veo_payload["parameters"]["aspectRatio"] == "9:16"
        assert "bytesBase64Encoded" in veo_payload["instances"][0]["image"]

    # 5. Verify Veo Billing Error produces clear Khmer Google AI Studio Billing guidance
    mock_billing_err = MagicMock()
    mock_billing_err.status_code = 403
    mock_billing_err.text = '{"error": {"message": "Veo is only accessible to billed users. Please enable billing."}}'
    with patch("media_gen_service.enhance_media_prompt", return_value="Cinematic ocean wave"), \
         patch("requests.post", return_value=mock_billing_err):
        ok, vid_bytes, _, err_kh = generate_ai_video("រលកសមុទ្រ", api_key="fake_key")
        assert ok is False
        assert vid_bytes is None
        assert "Billing" in err_kh
        assert "Google AI Studio" in err_kh

    # 6. Verify TelegramBot end-to-end routing (/img, Free MP4 Video, Free 10s Cinematic Mini App Fallback, Image-to-Video)
    import re
    import tempfile
    from preview_service import PreviewStore
    from media_gen_service import generate_free_ai_video

    with tempfile.TemporaryDirectory() as tmp_vid_dir:
        bot = TelegramBot(token="fake_token")
        bot.preview_store = PreviewStore(storage_dir=tmp_vid_dir)
        actions = []
        sent_photos = []
        sent_videos = []
        sent_docs = []
        sent_msgs = []
        bot.send_chat_action = lambda cid, act: actions.append(act)
        bot.send_photo = lambda chat_id, photo_bytes, **kw: (sent_photos.append((chat_id, photo_bytes, kw)) or True)
        bot.send_video = lambda chat_id, video, **kw: (sent_videos.append((chat_id, video, kw)) or True)
        bot.send_document = lambda **kw: (sent_docs.append(kw) or "BQACFAKE_VID_HTML_FID")
        bot.send_message = lambda cid, txt, **kw: (sent_msgs.append((cid, txt, kw)) or True)
        bot.get_file_bytes = lambda fid: b"FAKE_UPLOADED_PHOTO"

        import bot_core
        with patch.object(bot_core, "generate_ai_image", return_value=(True, b"PNG_BYTES", "Enhanced", "Pollinations AI (Free HD)")), \
             patch.object(bot_core, "generate_free_ai_video", return_value={
                 "success": True, "mode": "mp4", "video_bytes": b"MP4_BYTES",
                 "enhanced_prompt": "Enhanced Vid", "model": "HuggingFace (Wan2.1)"
             }) as mock_bot_vid:
            # 6a. /img command
            bot.handle_update({"message": {"chat": {"id": 321}, "message_id": 1, "text": "/img ប្រាសាទអង្គរវត្ត"}})
            assert "upload_photo" in actions
            assert len(sent_photos) == 1
            assert sent_photos[0][1] == b"PNG_BYTES"

            # 6b. Photo + Caption Image-to-Video (direct MP4 mode)
            actions.clear()
            bot.handle_update({
                "message": {
                    "chat": {"id": 321},
                    "message_id": 2,
                    "caption": "បង្កើតវីដេអូ ឱ្យរូបនេះមានចលនាស្រទន់",
                    "photo": [{"file_id": "ph_1"}]
                }
            })
            assert "upload_video" in actions
            assert len(sent_videos) == 1
            assert sent_videos[0][1] == b"MP4_BYTES"
            assert sent_videos[0][2].get("supports_streaming") is True
            assert mock_bot_vid.call_args[1]["image_bytes"] == b"FAKE_UPLOADED_PHOTO"

        # 6c. 100% Free Unlimited 10s Cinematic Mini App Fallback (when free GPU video APIs are unavailable)
        sent_docs.clear()
        sent_msgs.clear()
        with patch("media_gen_service.enhance_media_prompt", return_value="Golden dragon over misty mountains"), \
             patch("media_gen_service._try_pollinations_video", return_value=(None, None)), \
             patch("media_gen_service._try_free_hf_video", return_value=(None, None)):
            bot.handle_update({
                "message": {
                    "chat": {"id": 321},
                    "message_id": 3,
                    "text": "/video នាគមាសហោះលើភ្នំ 16:9",
                    "reply_to_message": {"photo": [{"file_id": "ph_replied"}]}
                }
            })
            assert len(sent_docs) == 1
            assert sent_docs[0]["filename"].endswith("_video_10s.html")
            assert b"telegram-web-app.js" in sent_docs[0]["file_bytes"]
            assert b"image.pollinations.ai/prompt/" in sent_docs[0]["file_bytes"]
            assert len(sent_msgs) == 1
            kb = sent_msgs[0][2]["reply_markup"]["inline_keyboard"]
            assert "/api/preview/app_" in kb[0][0]["web_app"]["url"]

    # 7. Verify 9-Word Rule + Probing Questions & Academic/Code Exemption in SYSTEM_INSTRUCTION
    assert "9-WORD RULE" in SYSTEM_INSTRUCTION
    assert "Maximum 9 words" in SYSTEM_INSTRUCTION
    assert "ត្រឹមតែ ៩ ពាក្យចុះក្រោម" in SYSTEM_INSTRUCTION
    assert "សំណួរដេញដោល" in SYSTEM_INSTRUCTION
    assert "លើកលែងច្បាប់ ៩ ពាក្យ" in SYSTEM_INSTRUCTION

    # 8. Verify vercel.json Hobby-safe configuration (sin1 region only, NO crons, NO functions error)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vercel.json"), "r", encoding="utf-8") as f:
        vj = json.load(f)
        assert vj["regions"] == ["sin1"], vj
        assert "crons" not in vj, vj
        assert "functions" not in vj, vj

    print("✓ AI Image Generator (100% Free Pollinations), Free 10s Video Generator & 9-Word Rule tests passed.")


def test_gemini_live_opposite_gender_voice_and_prosody():
    print("Testing Gemini Live Single-Call Audio JSON, Opposite-Gender Edge TTS & Expressive Prosody...")
    import asyncio
    from unittest.mock import patch, MagicMock
    from voice_service import (
        select_opposite_gender_voice,
        get_emotion_prosody,
        text_to_speech_async,
    )

    # 1. Verify Opposite-Gender Voice Mapping across all 4 languages (km, en, zh, ja)
    # Male speaker -> Female AI voice
    assert select_opposite_gender_voice("male", "km") == "km-KH-SreymomNeural"
    assert select_opposite_gender_voice("male", "en") == "en-US-AvaNeural"
    assert select_opposite_gender_voice("male", "zh") == "zh-CN-XiaoxiaoNeural"
    assert select_opposite_gender_voice("male", "ja") == "ja-JP-NanamiNeural"

    # Female speaker -> Male AI voice
    assert select_opposite_gender_voice("female", "km") == "km-KH-PisethNeural"
    assert select_opposite_gender_voice("female", "en") == "en-US-AndrewNeural"
    assert select_opposite_gender_voice("female", "zh") == "zh-CN-YunxiNeural"
    assert select_opposite_gender_voice("female", "ja") == "ja-JP-KeitaNeural"

    # 2. Verify Expressive Prosody (rate & pitch per emotion)
    assert get_emotion_prosody("cheerful") == ("+5%", "+3Hz")
    assert get_emotion_prosody("curious") == ("+5%", "+2Hz")
    assert get_emotion_prosody("caring") == ("-5%", "-2Hz")
    assert get_emotion_prosody("sassy") == ("+3%", "+2Hz")
    assert get_emotion_prosody("angry") == ("+6%", "-2Hz")

    # 3. Verify Edge TTS receives exact opposite-gender voice + rate + pitch
    mock_comm = MagicMock()
    async def mock_stream():
        yield {"type": "audio", "data": b"mock_live_voice_mp3"}
    mock_comm.stream = mock_stream

    with patch("edge_tts.Communicate", return_value=mock_comm) as mock_edge:
        audio = asyncio.run(
            text_to_speech_async(
                "អូ៎ អញ្ចឹងហ្អេ៎? ហើយញ៉ាំបាយនៅ?",
                speaker_gender="female",
                language="km",
                emotion="cheerful"
            )
        )
        assert audio == b"mock_live_voice_mp3"
        args, kwargs = mock_edge.call_args
        assert args[1] == "km-KH-PisethNeural"  # Female speaker -> Male Khmer voice
        assert kwargs["rate"] == "+5%"
        assert kwargs["pitch"] == "+3Hz"

    # 4. Verify GeminiSolver.solve_voice_live single-call multimodal audio + JSON parsing
    solver = GeminiSolver(api_key="fake_key", model="gemini-3.1-flash-lite")
    mock_live_resp = MagicMock()
    mock_live_resp.status_code = 200
    mock_live_resp.json.return_value = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": json.dumps({
                        "speaker_gender": "female",
                        "language": "km",
                        "emotion": "caring",
                        "reply_text": "អូ៎ ហត់ណាស់មែនទេ? ចុះញ៉ាំបាយហើយនៅ? ค่า"
                    }, ensure_ascii=False)
                }]
            }
        }]
    }
    with patch("requests.post", return_value=mock_live_resp) as mock_post:
        ok, meta = solver.solve_voice_live(b"FAKE_OGG_AUDIO", mime_type="audio/ogg", chat_id=44556)
        assert ok is True
        assert "gemini-2.5-flash" in mock_post.call_args[0][0]
        sent_payload = mock_post.call_args[1]["json"]
        assert sent_payload["generationConfig"]["responseMimeType"] == "application/json"
        assert meta["speaker_gender"] == "female"
        assert meta["language"] == "km"
        assert meta["emotion"] == "caring"
        assert "ค่า" not in meta["reply_text"]  # Strict no-Thai enforcement
        assert "ហត់ណាស់មែនទេ" in meta["reply_text"]

    # 5. End-to-end TelegramBot voice flow using solve_voice_live -> opposite-gender TTS -> sendVoice
    bot = TelegramBot(token="fake_token")
    actions = []
    sent_voices = []
    bot.send_chat_action = lambda cid, act: actions.append(act)
    bot.get_file_bytes = lambda fid: b"FAKE_OGG_VOICE"
    bot.send_voice = lambda cid, vb, **kw: (sent_voices.append((cid, vb)) or True)
    bot.solver.maybe_reflect = lambda cid, txt: None

    import bot_core
    with patch.object(
        bot.solver,
        "solve_voice_live",
        return_value=(True, {
            "speaker_gender": "male",
            "language": "en",
            "emotion": "curious",
            "reply_text": "Oh really? What are you up to next?"
        })
    ), patch.object(bot_core, "text_to_speech", return_value=b"LIVE_MP3_BUFFER") as mock_tts:
        bot.handle_update({
            "message": {
                "chat": {"id": 8899},
                "message_id": 55,
                "voice": {"file_id": "ogg_live_1", "duration": 2}
            }
        })
        assert "record_voice" in actions
        assert mock_tts.called
        tts_kwargs = mock_tts.call_args[1]
        assert tts_kwargs["speaker_gender"] == "male"
        assert tts_kwargs["language"] == "en"
        assert tts_kwargs["emotion"] == "curious"
        assert len(sent_voices) == 1
        assert sent_voices[0][1] == b"LIVE_MP3_BUFFER"

    print("✓ Gemini Live Single-Call Audio JSON, Opposite-Gender Edge TTS & Expressive Prosody passed.")


def test_hybrid_public_and_private_video_downloader():
    print("Testing Hybrid Public & Private Video Downloader (FB_COOKIE, YT_COOKIE, TT_COOKIE & Private Buffer Upload)...")
    from unittest.mock import patch, MagicMock
    import video_service
    from video_service import (
        detect_video_url,
        extract_facebook_private_video,
        extract_tiktok_private_video,
        extract_youtube_private_video,
        fetch_video_buffer,
    )

    # 1. Verify Facebook private group post URL detection
    det_grp = detect_video_url("https://www.facebook.com/groups/123456789/posts/987654321/")
    assert det_grp is not None and det_grp[1] == "facebook"

    # 2. Test Facebook Private Extractor (FB_COOKIE -> browser_native_hd_url + unescape \/)
    fb_private_html = (
        '<html><head><meta property="og:title" content="Private Group Video ค่า"></head>'
        '<body><script>{"browser_native_hd_url":"https:\\/\\/video.xx.fbcdn.net\\/v\\/t42\\/private_hd.mp4?efg=1&amp;oe=2"}</script></body></html>'
    )
    mock_fb_resp = MagicMock()
    mock_fb_resp.status_code = 200
    mock_fb_resp.url = "https://www.facebook.com/groups/123/posts/456/"
    mock_fb_resp.text = fb_private_html
    with patch("requests.get", return_value=mock_fb_resp) as mock_fb_get:
        res = extract_facebook_private_video("https://www.facebook.com/groups/123/posts/456/", "c_user=1; xs=secret;")
        assert res is not None and res["success"] is True
        assert res["is_private"] is True
        assert res["requires_buffer"] is True
        assert res["direct_url"].startswith("https://video.xx.fbcdn.net/v/t42/private_hd.mp4")
        assert "ค่า" not in res["title"]
        assert mock_fb_get.call_args[1]["headers"]["Cookie"] == "c_user=1; xs=secret;"

    # 3. Test TikTok Private Extractor (TT_COOKIE -> __UNIVERSAL_DATA_FOR_REHYDRATION__ playAddr)
    tt_json = json.dumps({
        "__DEFAULT_SCOPE__": {
            "webapp.video-detail": {
                "itemInfo": {
                    "itemStruct": {
                        "desc": "Friends Only TikTok",
                        "author": {"nickname": "Sokha"},
                        "video": {"playAddr": "https://v16-webapp.tiktok.com/private/vid.mp4"}
                    }
                }
            }
        }
    })
    mock_tt_resp = MagicMock()
    mock_tt_resp.status_code = 200
    mock_tt_resp.text = f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{tt_json}</script></html>'
    with patch("requests.get", return_value=mock_tt_resp) as mock_tt_get:
        res_tt = extract_tiktok_private_video("https://www.tiktok.com/@sokha/video/999", "sessionid=tt_secret;")
        assert res_tt is not None and res_tt["success"] is True
        assert res_tt["is_private"] is True
        assert res_tt["direct_url"] == "https://v16-webapp.tiktok.com/private/vid.mp4"
        assert res_tt["author"] == "Sokha"
        assert mock_tt_get.call_args[1]["headers"]["Cookie"] == "sessionid=tt_secret;"

    # 4. Test YouTube Private Extractor (YT_COOKIE + SAPISIDHASH -> InnerTube player streamingData < 48MB)
    mock_yt_resp = MagicMock()
    mock_yt_resp.status_code = 200
    mock_yt_resp.json.return_value = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {"title": "Unlisted Lesson", "author": "Teacher Dara"},
        "streamingData": {
            "formats": [
                {
                    "mimeType": 'video/mp4; codecs="avc1.64001F, mp4a.40.2"',
                    "height": 720,
                    "qualityLabel": "720p",
                    "contentLength": str(12 * 1024 * 1024),
                    "url": "https://rr1.googlevideo.com/videoplayback?private=1"
                }
            ]
        }
    }
    with patch("requests.post", return_value=mock_yt_resp) as mock_yt_post:
        res_yt = extract_youtube_private_video(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "dQw4w9WgXcQ",
            "SAPISID=abc123; SID=xyz456"
        )
        assert res_yt is not None and res_yt["success"] is True
        assert res_yt["is_private"] is True
        assert res_yt["direct_url"] == "https://rr1.googlevideo.com/videoplayback?private=1"
        sent_hdrs = mock_yt_post.call_args[1]["headers"]
        assert "SAPISIDHASH " in sent_hdrs.get("Authorization", "")
        assert sent_hdrs["Cookie"] == "SAPISID=abc123; SID=xyz456"

    # 5. Test fetch_video_buffer forwards Cookie & Referer headers in memory
    mock_stream = MagicMock()
    mock_stream.status_code = 200
    mock_stream.headers = {"Content-Length": "18"}
    mock_stream.iter_content.return_value = [b"PRIVATE_MP4_BUFFER"]
    with patch("requests.get", return_value=mock_stream) as mock_buf_get:
        buf, sz = fetch_video_buffer(
            "https://video.xx.fbcdn.net/private.mp4",
            cookie="c_user=1; xs=secret;",
            referer="https://www.facebook.com/"
        )
        assert buf == b"PRIVATE_MP4_BUFFER"
        assert sz == 18
        buf_hdrs = mock_buf_get.call_args[1]["headers"]
        assert buf_hdrs["Cookie"] == "c_user=1; xs=secret;"
        assert buf_hdrs["Referer"] == "https://www.facebook.com/"

    # 6. Test TelegramBot Private Buffer Upload (skips direct URL) + Expired Cookie Notice + >50MB Notice
    bot = TelegramBot(token="fake_token")
    sent_videos = []
    sent_msgs = []
    bot.send_chat_action = lambda cid, act: None
    bot.send_video = lambda cid, vid, **kw: (sent_videos.append((cid, vid, kw)) or True)
    bot.send_message = lambda cid, txt, **kw: (sent_msgs.append((cid, txt, kw)) or True)

    import bot_core
    # 6a. Private video goes straight to memory buffer upload (NOT URL string)
    with patch.object(bot_core, "extract_video_info", return_value={
        "success": True,
        "direct_url": "https://video.xx.fbcdn.net/private_hd.mp4",
        "title": "Group Reel",
        "author": "FB Group",
        "platform": "Facebook",
        "platform_code": "facebook",
        "is_private": True,
        "requires_buffer": True,
        "auth_cookie": "c_user=1; xs=abc;",
        "referer": "https://www.facebook.com/",
    }), patch.object(bot_core, "fetch_video_buffer", return_value=(b"PRIVATE_BYTES", 1024)) as mock_fb_buf:
        bot.handle_update({"message": {"chat": {"id": 900}, "message_id": 10, "text": "https://www.facebook.com/reel/999"}})
        assert mock_fb_buf.called
        assert mock_fb_buf.call_args[1]["cookie"] == "c_user=1; xs=abc;"
        assert len(sent_videos) == 1
        assert sent_videos[0][1] == b"PRIVATE_BYTES"
        assert sent_videos[0][2].get("supports_streaming") is True

    # 6b. Private video > 50MB notifies user clearly
    sent_msgs.clear()
    with patch.object(bot_core, "extract_video_info", return_value={
        "success": True,
        "direct_url": "https://video.xx.fbcdn.net/huge_private.mp4",
        "title": "Huge Private",
        "author": "FB",
        "platform": "Facebook",
        "platform_code": "facebook",
        "is_private": True,
        "requires_buffer": True,
        "auth_cookie": "c_user=1;",
        "referer": "https://www.facebook.com/",
    }), patch.object(bot_core, "fetch_video_buffer", return_value=(None, 65 * 1024 * 1024)):
        bot.handle_update({"message": {"chat": {"id": 900}, "message_id": 11, "text": "https://www.facebook.com/reel/888"}})
        assert len(sent_msgs) == 1
        assert "50MB" in sent_msgs[0][1]

    # 6c. Expired cookie sends clear Khmer Vercel Settings notice
    sent_msgs.clear()
    with patch.object(bot_core, "extract_video_info", return_value={
        "success": False,
        "direct_url": None,
        "platform_code": "facebook",
        "cookie_env": "FB_COOKIE",
        "cookie_configured": True,
        "error_reason": "cookie_expired",
    }):
        bot.handle_update({"message": {"chat": {"id": 900}, "message_id": 12, "text": "https://www.facebook.com/reel/777"}})
        assert len(sent_msgs) == 1
        assert "FB_COOKIE" in sent_msgs[0][1]
        assert "Vercel Settings" in sent_msgs[0][1]

    print("✓ Hybrid Public & Private Video Downloader tests passed.")


def test_youtube_multilayer_extractor_and_error_reasons():
    print("Testing YouTube Clean ID Extractor, Multi-Layer Mobile InnerTube/Cobalt/Invidious & Error Reason Debugging...")
    from unittest.mock import patch, MagicMock
    import video_service
    from video_service import (
        extract_youtube_video_id,
        extract_youtube_video,
        _extract_youtube_via_innertube_mobile,
    )

    # 1. Verify whitespace cleanup & 11-char ID extraction across all formats
    assert extract_youtube_video_id("https://youtu.be/xduZESxxtmI ?si=oa3lrt_vA26d8nQ0") == "xduZESxxtmI"
    assert extract_youtube_video_id("https://youtu.be/xduZESxxtmI?si=oa3lrt_vA26d8nQ0") == "xduZESxxtmI"
    assert extract_youtube_video_id("https://www.youtube.com/watch?v=xduZESxxtmI&t=12s") == "xduZESxxtmI"
    assert extract_youtube_video_id("https://youtube.com/shorts/xduZESxxtmI?feature=share") == "xduZESxxtmI"
    assert extract_youtube_video_id("https://music.youtube.com/watch?v=xduZESxxtmI") == "xduZESxxtmI"
    assert extract_youtube_video_id("https://www.youtube.com/live/xduZESxxtmI") == "xduZESxxtmI"

    # 2. Layer 1: InnerTube ANDROID mobile client returns progressive MP4 + prefer_buffer + matching UA
    mock_it = MagicMock()
    mock_it.status_code = 200
    mock_it.json.return_value = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {"title": "អុីវា ស្រឡាញ់រាប់ឆ្នាំ ! Eva", "author": "Town Official"},
        "streamingData": {
            "formats": [{
                "mimeType": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"',
                "height": 360,
                "qualityLabel": "360p",
                "contentLength": str(4 * 1024 * 1024),
                "url": "https://rr6.googlevideo.com/videoplayback?itag=18"
            }]
        }
    }
    with patch("requests.post", return_value=mock_it) as mock_post:
        res, reason = _extract_youtube_via_innertube_mobile("https://www.youtube.com/watch?v=xduZESxxtmI", "xduZESxxtmI")
        assert res is not None and res["success"] is True
        assert res["prefer_buffer"] is True
        assert "com.google.android.youtube" in res["user_agent"]
        assert res["direct_url"] == "https://rr6.googlevideo.com/videoplayback?itag=18"
        assert mock_post.call_args[1]["json"]["context"]["client"]["clientName"] == "ANDROID"

    # 3a-0. Layer 1 (Loader/SaveNow Proxy API): parallel 720p/360p poll + mp3 poll -> non-googlevideo CDN URL
    def _fake_loader_get(url, **kw):
        params = kw.get("params") or {}
        fmt = params.get("format", "")
        r = MagicMock(status_code=200)
        if "/ajax/download.php" in url:
            r.json.return_value = {
                "id": f"job_{fmt}",
                "title": "រំខានអូនយូរពេកហើយ (ប្រុស)",
                "progress_url": f"https://p.savenow.to/ajax/progress.php?id=job_{fmt}",
            }
        elif "progress.php" in url:
            if "job_720" in url:
                r.json.return_value = {"progress": 1000, "success": 0, "text": "YouTube blocking 720p"}
            elif "job_mp3" in url:
                r.json.return_value = {"progress": 1000, "success": 1, "download_url": "https://leo3.savenow.to/dl/MmTwMGdr78w.mp3"}
            else:
                r.json.return_value = {"progress": 1000, "success": 1, "download_url": "https://leo3.savenow.to/dl/MmTwMGdr78w_360.mp4"}
        elif "oembed" in url:
            r.json.return_value = {"title": "រំខានអូនយូរពេកហើយ (ប្រុស)", "author_name": "Khmer Music Channel"}
        else:
            r.status_code = 404
        return r

    with patch("video_service.get_platform_cookie", return_value=""), \
         patch("time.sleep", return_value=None), \
         patch("requests.get", side_effect=_fake_loader_get):
        res_ldr = extract_youtube_video("https://youtu.be/MmTwMGdr78w")
        assert res_ldr is not None and res_ldr["success"] is True
        assert res_ldr["direct_url"] == "https://leo3.savenow.to/dl/MmTwMGdr78w_360.mp4"
        assert res_ldr["author"] == "Khmer Music Channel"
        res_ldr_mp3 = video_service.extract_youtube_audio("https://youtu.be/MmTwMGdr78w")
        assert res_ldr_mp3 is not None and res_ldr_mp3["direct_url"] == "https://leo3.savenow.to/dl/MmTwMGdr78w.mp3"

    # 3a-1. Layer 2 (yt-dlp Mobile Client Mode): player_client=["ios", "android_vr", "mweb"], no ffmpeg
    import sys as _sys
    fake_ytdlp_opts = []
    class _FakeYDL:
        def __init__(self, opts):
            fake_ytdlp_opts.append(opts)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def extract_info(self, u, download=False):
            return {
                "title": "Eva Official MV",
                "uploader": "Sunday Channel",
                "formats": [
                    {"url": "https://cdn-ydl.example/1080_noaud.mp4", "ext": "mp4", "height": 1080, "vcodec": "avc1", "acodec": "none"},
                    {"url": "https://cdn-ydl.example/360_prog.mp4", "ext": "mp4", "height": 360, "vcodec": "avc1", "acodec": "mp4a", "filesize": 6 * 1024 * 1024, "format_note": "360p"},
                ],
            }

    fake_ydl_mod = type(_sys)("yt_dlp")
    fake_ydl_mod.YoutubeDL = _FakeYDL
    with patch.dict(_sys.modules, {"yt_dlp": fake_ydl_mod}), \
         patch("video_service._try_loader_proxy_youtube", return_value=(None, "Loader down")), \
         patch("requests.get", return_value=MagicMock(status_code=404)):
        res_ydl = extract_youtube_video("https://youtu.be/xduZESxxtmI")
        assert res_ydl is not None and res_ydl["success"] is True
        assert res_ydl["direct_url"] == "https://cdn-ydl.example/360_prog.mp4"
        assert res_ydl["author"] == "Sunday Channel"
        assert fake_ytdlp_opts and fake_ytdlp_opts[0]["extractor_args"]["youtube"]["player_client"] == ["ios", "android_vr", "mweb"]

    # 3a. Layer 3 (Cobalt API Tunnel): downloadMode="auto" returns tunnel URL when Layer 1 & 2 fail
    mock_cobalt_ok = MagicMock()
    mock_cobalt_ok.status_code = 200
    mock_cobalt_ok.json.return_value = {
        "status": "tunnel",
        "url": "https://cobalt-cdn.example/tunnel/xduZESxxtmI.mp4",
        "filename": "Eva Song.mp4"
    }
    with patch("video_service.get_platform_cookie", return_value=""), \
         patch("video_service._try_loader_proxy_youtube", return_value=(None, "Loader down")), \
         patch("video_service._try_ytdlp_mobile_youtube", return_value=(None, "yt-dlp down")), \
         patch("requests.post", return_value=mock_cobalt_ok) as mock_cob_post:
        res_cob = extract_youtube_video("https://youtu.be/xduZESxxtmI ?si=test")
        assert res_cob is not None and res_cob["success"] is True
        assert res_cob["direct_url"] == "https://cobalt-cdn.example/tunnel/xduZESxxtmI.mp4"
        assert mock_cob_post.call_args[1]["json"]["downloadMode"] == "auto"

    # 3b. Layer 3b (Piped API Proxied Streams): Cobalt fails -> Piped videoOnly == False (720p/360p MP4)
    mock_piped_ok = MagicMock()
    mock_piped_ok.status_code = 200
    mock_piped_ok.json.return_value = {
        "title": "Eva Official MV ค่า",
        "uploader": "Sunday Production Official",
        "videoStreams": [
            {"url": "https://pipedproxy.example/video_only_1080.mp4", "mimeType": "video/mp4", "quality": "1080p", "videoOnly": True},
            {"url": "https://pipedproxy.example/prog_720.mp4", "mimeType": "video/mp4", "quality": "720p", "videoOnly": False, "contentLength": 18 * 1024 * 1024},
            {"url": "https://pipedproxy.example/prog_360.mp4", "mimeType": "video/mp4", "quality": "360p", "videoOnly": False, "contentLength": 5 * 1024 * 1024},
        ],
        "audioStreams": [
            {"url": "https://pipedproxy.example/audio_128.m4a", "mimeType": "audio/mp4", "bitrate": 128000}
        ],
    }
    mock_fail = MagicMock(status_code=503)
    with patch("video_service.get_platform_cookie", return_value=""), \
         patch("video_service._try_loader_proxy_youtube", return_value=(None, "Loader down")), \
         patch("video_service._try_ytdlp_mobile_youtube", return_value=(None, "yt-dlp down")), \
         patch("requests.post", return_value=mock_fail), \
         patch("requests.get", return_value=mock_piped_ok):
        res_piped = extract_youtube_video("https://youtu.be/xduZESxxtmI")
        assert res_piped is not None and res_piped["success"] is True
        assert res_piped["direct_url"] == "https://pipedproxy.example/prog_720.mp4"
        assert res_piped["candidates"][1]["url"] == "https://pipedproxy.example/prog_360.mp4"
        assert res_piped["author"] == "Sunday Production Official"
        assert "ค่า" not in res_piped["title"]

    # 3c. Layer 4 (Invidious Local Proxy): Piped fails -> Invidious /latest_version?id=<id>&itag=22|18&local=true
    mock_inv_ok = MagicMock()
    mock_inv_ok.status_code = 200
    mock_inv_ok.json.return_value = {
        "title": "Eva Song",
        "author": "Sunday Channel",
        "formatStreams": [
            {"itag": "18", "container": "mp4", "qualityLabel": "360p", "url": "/latest_version?id=xduZESxxtmI&itag=18"}
        ],
        "adaptiveFormats": [],
    }
    with patch("video_service.get_platform_cookie", return_value=""), \
         patch.dict(os.environ, {"INVIDIOUS_API_URL": "https://inv-proxy.example"}, clear=False), \
         patch("video_service._try_loader_proxy_youtube", return_value=(None, "Loader down")), \
         patch("video_service._try_ytdlp_mobile_youtube", return_value=(None, "yt-dlp down")), \
         patch("video_service._try_cobalt_youtube", return_value=(None, "Cobalt down")), \
         patch("video_service._try_piped_youtube", return_value=(None, "Piped down")), \
         patch("requests.get", return_value=mock_inv_ok):
        res_inv = extract_youtube_video("https://youtu.be/xduZESxxtmI")
        assert res_inv is not None and res_inv["success"] is True
        assert "local=true" in res_inv["direct_url"] and "inv-proxy.example/latest_version" in res_inv["direct_url"]
        assert any("itag=18&local=true" in c["url"] for c in res_inv["candidates"])

    # 3d. Verify Clipto `extension='m4a', is_audio=True` (itag=18 progressive MP4) + oEmbed real channel name
    mock_clipto_m4a = MagicMock()
    mock_clipto_m4a.status_code = 200
    mock_clipto_m4a.json.return_value = {
        "success": True,
        "title": "អុីវា ស្រឡាញ់រាប់ឆ្នាំ ! Eva ค่า",
        "author": "",
        "medias": [
            {"type": "video", "extension": "mp4", "quality": "360p", "contentLength": "473871", "url": "https://rr3.googlevideo.com/videoplayback?itag=134"},
            {"type": "video", "extension": "m4a", "quality": "360p", "is_audio": True, "contentLength": "4212472", "url": "https://rr3.googlevideo.com/videoplayback?itag=18&mime=video%2Fmp4"},
            {"type": "audio", "extension": "m4a", "quality": "130kbps", "contentLength": "4094108", "url": "https://rr3.googlevideo.com/videoplayback?itag=140"},
        ],
    }
    mock_oembed = MagicMock()
    mock_oembed.status_code = 200
    mock_oembed.json.return_value = {"title": "អុីវា ស្រឡាញ់រាប់ឆ្នាំ ! Eva", "author_name": "Sunday Production Official"}
    with patch("requests.post", return_value=mock_clipto_m4a), patch("requests.get", return_value=mock_oembed):
        res_m4a, _ = video_service._try_clipto_youtube("https://www.youtube.com/watch?v=xduZESxxtmI")
        assert res_m4a is not None
        assert "itag=18" in res_m4a["direct_url"], res_m4a
        assert res_m4a["author"] == "Sunday Production Official", res_m4a
        assert "ค่า" not in res_m4a["title"]
        assert res_m4a["prefer_buffer"] is True
        assert "itag=140" in (res_m4a.get("audio_url") or "")

    # 3e. Verify fetch_video_to_file rejects HTML pages & corrupted <100KB files, accepts real >100KB MP4
    import tempfile as _tf_dl
    with _tf_dl.TemporaryDirectory() as dl_dir:
        dest_dl = os.path.join(dl_dir, "yt_test.mp4")
        mock_html_resp = MagicMock(status_code=200, headers={"Content-Type": "text/html; charset=utf-8"})
        with patch("requests.get", return_value=mock_html_resp):
            p_html, _ = video_service.fetch_video_to_file("https://proxy.example/bad", dest_path=dest_dl, min_bytes=100 * 1024)
            assert p_html is None and not os.path.exists(dest_dl)

        mock_tiny_resp = MagicMock(status_code=200, headers={"Content-Type": "video/mp4", "Content-Length": "1024"})
        mock_tiny_resp.iter_content.return_value = [b"x" * 1024]
        with patch("requests.get", return_value=mock_tiny_resp):
            p_tiny, _ = video_service.fetch_video_to_file("https://proxy.example/tiny", dest_path=dest_dl, min_bytes=100 * 1024)
            assert p_tiny is None and not os.path.exists(dest_dl)

        valid_bytes = b"\x00\x00\x00\x18ftypmp42" + (b"A" * (120 * 1024))
        mock_good_resp = MagicMock(status_code=200, headers={"Content-Type": "video/mp4", "Content-Length": str(len(valid_bytes))})
        mock_good_resp.iter_content.return_value = [valid_bytes]
        with patch("requests.get", return_value=mock_good_resp):
            p_ok, sz_ok = video_service.fetch_video_to_file("https://proxy.example/good", dest_path=dest_dl, min_bytes=100 * 1024, max_bytes=49 * 1024 * 1024)
            assert p_ok == dest_dl and sz_ok == len(valid_bytes) and os.path.exists(dest_dl)

    # 4. Verify TelegramBot displays clear technical Reason on failure AND on >50MB oversized video
    bot = TelegramBot(token="fake_token")
    msgs = []
    bot.send_chat_action = lambda cid, act: None
    bot.send_message = lambda cid, txt, **kw: (msgs.append((cid, txt, kw)) or True)

    import bot_core
    with patch.object(bot_core, "extract_video_info", return_value={
        "success": False,
        "direct_url": None,
        "platform_code": "youtube",
        "cookie_env": "YT_COOKIE",
        "cookie_configured": False,
        "error_reason": "cookie_missing",
        "technical_reason": "YouTube blocked Vercel IP (LOGIN_REQUIRED) - Need YT_COOKIE",
    }):
        bot.handle_update({"message": {"chat": {"id": 901}, "message_id": 20, "text": "https://youtu.be/xduZESxxtmI"}})
        assert len(msgs) == 1
        assert "Reason:" in msgs[0][1]
        assert "YouTube blocked Vercel IP" in msgs[0][1]

    msgs.clear()
    with patch.object(bot_core, "extract_video_info", return_value={
        "success": True,
        "direct_url": "https://rr6.googlevideo.com/big_video.mp4",
        "title": "Long Concert HD",
        "author": "Channel",
        "platform": "YouTube",
        "platform_code": "youtube",
        "size": 75 * 1024 * 1024,
        "oversized": True,
    }):
        bot.handle_update({"message": {"chat": {"id": 901}, "message_id": 21, "text": "https://youtu.be/xduZESxxtmI"}})
        assert len(msgs) == 1
        assert "File size" in msgs[0][1]
        kb = msgs[0][2]["reply_markup"]["inline_keyboard"]
        # NEVER expose IP-locked raw googlevideo.com URL to user -> must use working Web Downloader URL + MP3 button
        assert "googlevideo.com" not in kb[0][0]["url"]
        assert "clipto.com" in kb[0][0]["url"] and "xduZESxxtmI" in kb[0][0]["url"]
        assert kb[1][0]["callback_data"] == "yt_mp3:xduZESxxtmI"

    # 6. Verify <49MB quality cascade (720p skipped/too large -> 360p downloaded to /tmp/yt_<id>.mp4 -> sendVideo file upload -> deleted) + yt_mp3 & /mp3
    import tempfile as _tf
    with _tf.TemporaryDirectory() as yt_tmp:
        tmp_vid_target = os.path.join(yt_tmp, "yt_xduZESxxtmI.mp4")
        tmp_aud_target = os.path.join(yt_tmp, "yt_xduZESxxtmI.mp3")

        dl_attempts = []

        def _fake_to_file(dl_url, dest_path=None, **kw):
            dl_attempts.append((dl_url, os.path.basename(dest_path or "")))
            if "720p" in dl_url:
                return None, 60 * 1024 * 1024  # 720p > 49MB -> step down to 360p!
            with open(dest_path, "wb") as out_f:
                out_f.write(b"REAL_MP4_OR_MP3_BYTES")
            return dest_path, 21

        uploaded_files = []
        uploaded_audios = []
        bot_yt = TelegramBot(token="fake_token")
        bot_yt.send_chat_action = lambda cid, act: None
        bot_yt.answer_callback_query = lambda cq, **kw: None
        bot_yt.send_message = lambda cid, txt, **kw: (msgs.append((cid, txt, kw)) or True)
        bot_yt.send_video = lambda cid, vid, **kw: (uploaded_files.append((cid, hasattr(vid, "read"), vid.read() if hasattr(vid, "read") else vid, kw)) or True)
        bot_yt.send_audio = lambda cid, aud, **kw: (uploaded_audios.append((cid, hasattr(aud, "read"), aud.read() if hasattr(aud, "read") else aud, kw)) or True)

        with patch.object(bot_core, "extract_video_info", return_value={
            "success": True,
            "direct_url": "https://cobalt-cdn.example/720p.mp4",
            "candidates": [
                {"url": "https://cobalt-cdn.example/720p.mp4", "quality": "720p"},
                {"url": "https://inv-proxy.example/latest_version?id=xduZESxxtmI&itag=18&local=true", "quality": "360p"},
            ],
            "title": "Eva Official MV",
            "author": "Sunday Production Official",
            "platform": "YouTube",
            "platform_code": "youtube",
            "prefer_buffer": True,
            "original_url": "https://www.youtube.com/watch?v=xduZESxxtmI",
        }), patch.object(bot_core, "get_tmp_media_path", side_effect=lambda fn: os.path.join(yt_tmp, fn)), \
             patch.object(bot_core, "fetch_video_to_file", side_effect=_fake_to_file):
            bot_yt.handle_update({"message": {"chat": {"id": 902}, "message_id": 30, "text": "https://youtu.be/xduZESxxtmI"}})
            assert len(dl_attempts) == 2 and "720p" in dl_attempts[0][0] and "itag=18" in dl_attempts[1][0]
            assert dl_attempts[1][1] == "yt_xduZESxxtmI.mp4"
            assert len(uploaded_files) == 1
            assert uploaded_files[0][1] is True and uploaded_files[0][2] == b"REAL_MP4_OR_MP3_BYTES"
            assert uploaded_files[0][3]["supports_streaming"] is True
            assert "Sunday Production Official" in uploaded_files[0][3]["caption"]
            assert uploaded_files[0][3]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "yt_mp3:xduZESxxtmI"
            assert not os.path.exists(tmp_vid_target), "Temp video must be cleaned up!"

        # 6b. When download fails WITHOUT oversize (403/timeout, total_size=None) -> NO fake `> 50 MB`!
        msgs.clear()
        with patch.object(bot_core, "extract_video_info", return_value={
            "success": True,
            "direct_url": "https://rr1.googlevideo.com/blocked.mp4",
            "title": "Blocked Stream",
            "author": "Real Channel",
            "platform": "YouTube",
            "platform_code": "youtube",
            "prefer_buffer": True,
            "original_url": "https://www.youtube.com/watch?v=xduZESxxtmI",
        }), patch.object(bot_core, "get_tmp_media_path", side_effect=lambda fn: os.path.join(yt_tmp, fn)), \
             patch.object(bot_core, "fetch_video_to_file", return_value=(None, None)):
            bot_yt.handle_update({"message": {"chat": {"id": 902}, "message_id": 31, "text": "https://youtu.be/xduZESxxtmI"}})
            assert len(msgs) == 1
            assert "> 50 MB" not in msgs[0][1] and "File size > 50MB" not in msgs[0][1]
            assert "Reason:" in msgs[0][1]
            assert "googlevideo.com" not in msgs[0][2]["reply_markup"]["inline_keyboard"][0][0]["url"]

        # 6c. Test clicking `🎵 ទាញយកជា MP3` callback (`yt_mp3:xduZESxxtmI`) AND `/mp3 <youtube_url>` command
        msgs.clear()
        with patch.object(bot_core, "extract_youtube_audio", return_value={
            "success": True,
            "direct_url": "https://cobalt-cdn.example/audio.mp3",
            "extension": "mp3",
            "title": "Eva Official MV",
            "author": "Sunday Production Official",
            "original_url": "https://www.youtube.com/watch?v=xduZESxxtmI",
        }), patch.object(bot_core, "get_tmp_media_path", side_effect=lambda fn: os.path.join(yt_tmp, fn)), \
             patch.object(bot_core, "fetch_video_to_file", side_effect=_fake_to_file):
            bot_yt.handle_update({"callback_query": {"id": "cq_mp3", "data": "yt_mp3:xduZESxxtmI", "message": {"chat": {"id": 902}, "message_id": 30}}})
            assert any("កំពុងទាញយក និងបំប្លែងជា MP3" in m[1] for m in msgs), msgs
            assert len(uploaded_audios) == 1
            assert uploaded_audios[0][1] is True and uploaded_audios[0][2] == b"REAL_MP4_OR_MP3_BYTES"
            assert uploaded_audios[0][3]["title"] == "Eva Official MV"
            assert uploaded_audios[0][3]["performer"] == "Sunday Production Official"
            assert not os.path.exists(tmp_aud_target), "Temp audio must be cleaned up!"

            # Also test `/mp3 https://youtu.be/xduZESxxtmI`
            uploaded_audios.clear()
            msgs.clear()
            bot_yt.handle_update({"message": {"chat": {"id": 902}, "message_id": 32, "text": "/mp3 https://youtu.be/xduZESxxtmI"}})
            assert any("កំពុងទាញយក និងបំប្លែងជា MP3" in m[1] for m in msgs), msgs
            assert len(uploaded_audios) == 1
            assert not os.path.exists(tmp_aud_target), "Temp audio must be cleaned up after /mp3!"

    print("✓ YouTube Multi-Layer Extractor & Error Reason Debugging passed.")


def test_cambodia_weather_and_home_address():
    print("Testing Cambodia Village/Commune/District/Province Geocoding, Persistent Home Address & Open-Meteo Weather...")
    import re
    import tempfile
    from unittest.mock import patch, MagicMock
    from weather_service import (
        HomeLocationStore,
        parse_home_address_intent,
        parse_weather_intent,
        geocode_cambodia_address,
        fetch_open_meteo_weather,
        format_weather_reply,
        get_default_location,
    )

    # 1. Test /setaddress & natural Khmer/English home-address intent parsing
    assert parse_home_address_intent("/setaddress ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ") == "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ"
    assert parse_home_address_intent("ខ្ញុំរស់នៅភូមិកំពង់ស្វាយ ឃុំកំពង់ស្វាយ ស្រុកកៀនស្វាយ ខេត្តកណ្តាល") == "ភូមិកំពង់ស្វាយ ឃុំកំពង់ស្វាយ ស្រុកកៀនស្វាយ ខេត្តកណ្តាល"
    assert parse_home_address_intent("ផ្ទះខ្ញុំនៅភូមិអូរជុំ ឃុំអូរជុំ ស្រុកអូរជុំ ខេត្តរតនគិរី") == "ភូមិអូរជុំ ឃុំអូរជុំ ស្រុកអូរជុំ ខេត្តរតនគិរី"
    assert parse_home_address_intent("I live in Banlung, Ratanakiri") == "Banlung, Ratanakiri"
    # Guards: generic chat or temporary weather query must NOT set home address
    assert parse_home_address_intent("ខ្ញុំនៅផ្ទះ") is None
    assert parse_home_address_intent("នៅសៀមរាបមេឃភ្លៀងអត់?") is None

    # 2. Test /weather & natural weather intent parsing (home vs temporary vs academic guard)
    assert parse_weather_intent("/weather") == {"location_query": None}
    assert parse_weather_intent("/weather សៀមរាប") == {"location_query": "សៀមរាប"}
    assert parse_weather_intent("ថ្ងៃនេះមេឃភ្លៀងអត់?") == {"location_query": None}
    assert parse_weather_intent("នៅសៀមរាបមេឃភ្លៀងអត់?") == {"location_query": "សៀមរាប"}
    assert parse_weather_intent("អាកាសធាតុនៅខេត្តបាត់ដំបង") == {"location_query": "ខេត្តបាត់ដំបង"}
    assert parse_weather_intent("weather in Kampot") == {"location_query": "Kampot"}
    assert parse_weather_intent("តើភ្លៀងកើតឡើងដោយសារអ្វី? ពន្យល់វដ្តទឹក") is None

    # 3. Test Smart Cambodia Geocoding via gemini-2.5-flash + googleSearch + JSON output
    mock_geo_resp = MagicMock()
    mock_geo_resp.status_code = 200
    mock_geo_resp.json.return_value = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": json.dumps({
                        "lat": 11.512345,
                        "lon": 104.934567,
                        "formatted_address": "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ ค่า"
                    }, ensure_ascii=False)
                }]
            }
        }]
    }
    with patch("requests.post", return_value=mock_geo_resp) as mock_geo_post:
        ok, geo = geocode_cambodia_address("ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ ភ្នំពេញ", api_key="fake_key")
        assert ok is True
        assert "gemini-2.5-flash" in mock_geo_post.call_args[0][0]
        sent_geo_payload = mock_geo_post.call_args[1]["json"]
        assert sent_geo_payload["tools"] == [{"googleSearch": {}}]
        assert sent_geo_payload["generationConfig"]["responseMimeType"] == "application/json"
        assert abs(geo["lat"] - 11.512345) < 1e-5
        assert abs(geo["lon"] - 104.934567) < 1e-5
        assert "ค่า" not in geo["formatted_address"]
        assert "ភូមិព្រែកតាគង់" in geo["formatted_address"]

    # 4. Test HomeLocationStore persistence (local JSON, KV, Firestore `home_location` field, & DEFAULT_* env fallback)
    with tempfile.TemporaryDirectory() as tmp_loc_dir:
        store_path = os.path.join(tmp_loc_dir, "home_locations.json")
        store = HomeLocationStore(storage_path=store_path)

        # 4a. Default env fallback for new user
        with patch.dict(os.environ, {"DEFAULT_LAT": "13.7394", "DEFAULT_LON": "106.9873", "DEFAULT_ADDRESS": "ក្រុងបានលុង ខេត្តរតនគិរី"}):
            loc_def, is_custom = store.get_user_or_default_location(77701)
            assert is_custom is False
            assert abs(loc_def["lat"] - 13.7394) < 1e-4
            assert loc_def["formatted_address"] == "ក្រុងបានលុង ខេត្តរតនគិរី"

        # 4b. Save home_location syncs to Vercel KV + Firestore `home_location` mapValue
        store.kv_url = "https://kv.example"
        store.kv_token = "tok_123"
        store.firebase_project = "demo-proj"
        mock_ok = MagicMock()
        mock_ok.status_code = 200
        with patch("requests.post", return_value=mock_ok) as mock_kv_p, \
             patch("requests.patch", return_value=mock_ok) as mock_fs_p:
            saved = store.save_home_location(77701, 11.5123, 104.9345, "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ")
            assert saved["formatted_address"] == "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ"
            assert mock_kv_p.called and "home_location:77701" in mock_kv_p.call_args[0][0]
            assert mock_fs_p.called
            fs_fields = mock_fs_p.call_args[1]["json"]["fields"]
            assert "home_location" in fs_fields
            assert fs_fields["home_location"]["mapValue"]["fields"]["formatted_address"]["stringValue"] == "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ"

        # Reload from disk to verify persistence
        store2 = HomeLocationStore(storage_path=store_path)
        loc_loaded, is_custom2 = store2.get_user_or_default_location(77701)
        assert is_custom2 is True
        assert loc_loaded["formatted_address"] == "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ"

    # 5. Test Open-Meteo Real-Time Weather parsing (Asia/Phnom_Penh) & Khmer formatting
    mock_om_resp = MagicMock()
    mock_om_resp.status_code = 200
    mock_om_resp.json.return_value = {
        "current": {
            "time": "2026-11-29T10:00",
            "temperature_2m": 31.4,
            "apparent_temperature": 35.2,
            "relative_humidity_2m": 68,
            "wind_speed_10m": 11.5,
            "precipitation": 0.0,
            "rain": 0.0,
            "weather_code": 80,
        },
        "hourly": {
            "time": ["2026-11-29T10:00", "2026-11-29T11:00", "2026-11-29T12:00"],
            "precipitation_probability": [40, 75, 60],
        },
        "daily": {
            "time": ["2026-11-29", "2026-11-30", "2026-12-01"],
            "weather_code": [80, 2, 0],
            "temperature_2m_max": [33.0, 34.0, 35.0],
            "temperature_2m_min": [24.0, 25.0, 24.5],
            "precipitation_probability_max": [75, 20, 10],
            "precipitation_sum": [5.2, 0.0, 0.0],
        }
    }
    with patch("requests.get", return_value=mock_om_resp) as mock_om_get:
        ok_w, weather = fetch_open_meteo_weather(11.5123, 104.9345)
        assert ok_w is True
        assert "timezone=Asia%2FPhnom_Penh" in mock_om_get.call_args[0][0]
        assert weather["temp_c"] == 31.4
        assert weather["humidity"] == 68
        assert weather["today_rain_prob"] == 75
        assert len(weather["daily"]) == 3

        msg = format_weather_reply(
            {"lat": 11.5123, "lon": 104.9345, "formatted_address": "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ"},
            weather,
            just_saved=True
        )
        assert "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ" in msg
        assert "31.4°C" in msg
        assert "75%" in msg

    # 6. End-to-End TelegramBot flow: /setaddress -> /weather -> Temporary Siem Reap (does NOT overwrite home!) -> Voice
    with tempfile.TemporaryDirectory() as tmp_bot_dir:
        bot = TelegramBot(token="fake_token")
        bot.location_store = HomeLocationStore(storage_path=os.path.join(tmp_bot_dir, "loc.json"))
        msgs = []
        voices = []
        bot.send_chat_action = lambda cid, act: None
        bot.send_message = lambda cid, txt, **kw: (msgs.append((cid, txt, kw)) or True)
        bot.send_voice = lambda cid, vb, **kw: (voices.append((cid, vb)) or True)
        bot.get_file_bytes = lambda fid: b"FAKE_VOICE_ADDR"

        import bot_core
        sample_weather = {
            "temp_c": 30.0, "feels_like_c": 33.0, "humidity": 70, "wind_kmh": 10.0,
            "precipitation_mm": 0.0, "weather_code": 2, "today_rain_prob": 30,
            "next_6h_rain_prob": 30, "daily": []
        }

        with patch.object(bot_core, "fetch_open_meteo_weather", return_value=(True, sample_weather)):
            # 6a. /setaddress saves home_location & immediately shows weather
            with patch.object(bot_core, "geocode_cambodia_address", return_value=(True, {
                "lat": 11.5123, "lon": 104.9345, "formatted_address": "ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ ខណ្ឌមានជ័យ រាជធានីភ្នំពេញ"
            })):
                bot.handle_update({"message": {"chat": {"id": 555}, "message_id": 1, "text": "/setaddress ភូមិព្រែកតាគង់ ឃុំចាក់អង្រែលើ"}})
                assert len(msgs) == 1
                assert "បានរក្សាទុកទីតាំងផ្ទះរបស់អ្នករួចរាល់" in msgs[0][1]
                assert "ភូមិព្រែកតាគង់" in msgs[0][1]

            # 6b. Natural query "ថ្ងៃនេះមេឃភ្លៀងអត់?" uses saved home_location
            msgs.clear()
            bot.handle_update({"message": {"chat": {"id": 555}, "message_id": 2, "text": "ថ្ងៃនេះមេឃភ្លៀងអត់?"}})
            assert len(msgs) == 1
            assert "ភូមិព្រែកតាគង់" in msgs[0][1]

            # 6c. Temporary query "នៅសៀមរាបមេឃភ្លៀងអត់?" checks Siem Reap WITHOUT overwriting home_location
            msgs.clear()
            with patch.object(bot_core, "geocode_cambodia_address", return_value=(True, {
                "lat": 13.3633, "lon": 103.8564, "formatted_address": "ក្រុងសៀមរាប ខេត្តសៀមរាប"
            })):
                bot.handle_update({"message": {"chat": {"id": 555}, "message_id": 3, "text": "នៅសៀមរាបមេឃភ្លៀងអត់?"}})
                assert len(msgs) == 1
                assert "សៀមរាប" in msgs[0][1]
                assert "បណ្ដោះអាសន្ន" in msgs[0][1]
                # CRITICAL: Verify original home_location in DB was NOT modified!
                still_home = bot.location_store.get_home_location(555)
                assert still_home is not None
                assert "ភូមិព្រែកតាគង់" in still_home["formatted_address"]

            # 6d. Voice message saying "ខ្ញុំរស់នៅភូមិ..." auto-saves home_location & sends voice + weather reply
            msgs.clear()
            voices.clear()
            with patch.object(bot.solver, "solve_voice_live", return_value=(True, {
                "speaker_gender": "male",
                "language": "km",
                "emotion": "cheerful",
                "transcript": "ខ្ញុំរស់នៅភូមិថ្មី ឃុំកំពង់ស្វាយ ស្រុកកៀនស្វាយ ខេត្តកណ្តាល",
                "reply_text": "បាទ ខ្ញុំចាំហើយ"
            })), patch.object(bot_core, "geocode_cambodia_address", return_value=(True, {
                "lat": 11.4901, "lon": 105.0123, "formatted_address": "ភូមិថ្មី ឃុំកំពង់ស្វាយ ស្រុកកៀនស្វាយ ខេត្តកណ្តាល"
            })), patch.object(bot_core, "text_to_speech", return_value=b"WEATHER_VOICE_MP3"):
                bot.handle_update({"message": {"chat": {"id": 555}, "message_id": 4, "voice": {"file_id": "v_home_1"}}})
                assert len(msgs) == 1
                assert "ភូមិថ្មី" in msgs[0][1]
                assert len(voices) == 1 and voices[0][1] == b"WEATHER_VOICE_MP3"
                updated_home = bot.location_store.get_home_location(555)
                assert updated_home is not None and "ភូមិថ្មី" in updated_home["formatted_address"]

    print("✓ Cambodia Weather, Smart Geocoding & Persistent Home Address tests passed.")


def test_smart_dual_model_routing_and_model_command():
    print("Testing Smart Auto-Model Router selectBestModel(), 25s Auto-Failover (Pro->Flash->Flash-Lite) & /model...")
    import re
    import tempfile
    import io as io_mod
    import contextlib
    import requests as req_lib
    from unittest.mock import patch, MagicMock
    from gemini_solver import (
        selectBestModel,
        should_use_pro_model,
        ModelPreferenceStore,
        FLASH_MODEL,
        FLASH_LITE_MODEL,
        PRO_MODEL,
    )

    # 1. Verify selectBestModel(text, hasPhoto, isVoice) exact routing rules
    # Fast Flash lane (Default)
    assert selectBestModel("សួស្តី អូនញ៉ាំបាយហើយនៅ?", False, False) == FLASH_MODEL
    assert selectBestModel("សួស្តី ថ្ងៃនេះយ៉ាងម៉េចដែរ?", False, True) == FLASH_MODEL
    assert selectBestModel("មើលជើងលេខថ្ងៃនេះ", False, False) == FLASH_MODEL
    assert selectBestModel("កាត់យល់សប្តិឃើញពស់", False, False) == FLASH_MODEL
    assert selectBestModel("សុំពាក្យបណ្ដៅមួយ", False, False) == FLASH_MODEL
    assert selectBestModel("និទានរឿងព្រេងខ្មែរឱ្យស្តាប់", False, False) == FLASH_MODEL

    # Deep Pro lane (Homework/Exams, Coding, Law/Medicine, Photo, >200 chars, Complex Voice)
    assert selectBestModel("ដោះស្រាយសមីការ 2x^2 + 3x - 5 = 0", False, False) == PRO_MODEL
    assert selectBestModel("វិញ្ញាសាប្រឡងគ្រូគណិតវិទ្យា", False, False) == PRO_MODEL
    assert selectBestModel("ជួយសរសេរកិច្ចតែងការមេរៀនរូបវិទ្យា", False, False) == PRO_MODEL
    assert selectBestModel("មាត្រា ៣១ ក្រមព្រហ្មទណ្ឌ ច្បាប់ការងារ", False, False) == PRO_MODEL
    assert selectBestModel("ជួយវិភាគលទ្ធផលឈាម និងរោគវិនិច្ឆ័យ", False, False) == PRO_MODEL
    assert selectBestModel("សរសេរកូដ Python ឬ react debug script", False, False) == PRO_MODEL
    assert selectBestModel("បង្កើតវេបសាយ mini app", False, False) == PRO_MODEL
    assert selectBestModel("សូមពិនិត្យតារាងនេះ", True, False) == PRO_MODEL
    assert selectBestModel("ក" * 205, False, False) == PRO_MODEL  # >200 chars -> Pro
    assert selectBestModel("ដោះស្រាយសមីការអាំងតេក្រាល", False, True) == PRO_MODEL  # Complex voice -> Pro
    assert should_use_pro_model("បង្កើតហ្គេម", is_code_request=True) is True

    with tempfile.TemporaryDirectory() as tmp_dir:
        pref_path = os.path.join(tmp_dir, "model_prefs.json")
        # 1b. Verify GEMINI_MODEL env var does NOT lock single-model routing!
        with patch.dict(os.environ, {"GEMINI_MODEL": "gemini-1.5-flash"}):
            unlocked_solver = GeminiSolver(api_key="fake_key")
            unlocked_solver.model_pref_store = ModelPreferenceStore(storage_path=pref_path)
            assert unlocked_solver.resolve_models(prompt="សួស្តី", chat_id=8800)[0] == FLASH_MODEL
            assert unlocked_solver.resolve_models(prompt="ដោះស្រាយលំហាត់គណិត", chat_id=8800)[0] == PRO_MODEL

        solver = GeminiSolver(api_key="fake_key", model="gemini-3.1-flash-lite")
        solver.model_pref_store = ModelPreferenceStore(storage_path=pref_path)

        # 2. Casual chat in Auto mode -> calls gemini-2.5-flash with thinkingConfig.thinkingBudget == 0 + logs [Auto-Router]
        mock_ok = MagicMock()
        mock_ok.status_code = 200
        mock_ok.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "សួស្តី! ញ៉ាំហើយ នៅចាំឯងហ្នឹង?"}]}}]
        }
        buf_out = io_mod.StringIO()
        with patch("requests.post", return_value=mock_ok) as mock_post, contextlib.redirect_stdout(buf_out):
            ok, ans = solver.solve("សួស្តី ញ៉ាំបាយនៅ?", chat_id=8801)
            assert ok is True
            assert FLASH_MODEL in mock_post.call_args[0][0]
            gen_cfg = mock_post.call_args[1]["json"]["generationConfig"]
            assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}
            assert solver.last_model_used == FLASH_MODEL
        assert "[Auto-Router] Selected model: gemini-2.5-flash" in buf_out.getvalue()

        # 3. Academic / Math / Code in Auto mode -> calls gemini-2.5-pro first with 25s timeout + logs [Auto-Router]
        mock_pro_ok = MagicMock()
        mock_pro_ok.status_code = 200
        mock_pro_ok.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "ចម្លើយសមីការគឺ x = 1"}]}}]
        }
        buf_pro = io_mod.StringIO()
        with patch("requests.post", return_value=mock_pro_ok) as mock_post_pro, contextlib.redirect_stdout(buf_pro):
            ok, ans = solver.solve("ដោះស្រាយលំហាត់គណិតវិទ្យា 2x + 4 = 6", chat_id=8801)
            assert ok is True
            assert PRO_MODEL in mock_post_pro.call_args[0][0]
            assert mock_post_pro.call_args[1]["timeout"] == 25.0
            assert "thinkingConfig" not in mock_post_pro.call_args[1]["json"]["generationConfig"]
            assert solver.last_model_used == PRO_MODEL
        assert "[Auto-Router] Selected model: gemini-2.5-pro" in buf_pro.getvalue()

        # 4. Auto-Failover: gemini-2.5-pro HTTP 429 -> gemini-2.5-flash HTTP 503 -> gemini-2.5-flash-lite 200 OK!
        mock_429 = MagicMock()
        mock_429.status_code = 429
        mock_429.text = "Quota exceeded"
        mock_503 = MagicMock()
        mock_503.status_code = 503
        mock_503.text = "Service unavailable"
        with patch("requests.post", side_effect=[mock_429, mock_503, mock_ok]) as mock_fb_chain:
            ok, ans = solver.solve("វិញ្ញាសាប្រឡងគ្រូ រូបវិទ្យា", chat_id=8801)
            assert ok is True
            assert mock_fb_chain.call_count == 3
            assert PRO_MODEL in mock_fb_chain.call_args_list[0][0][0]
            assert FLASH_MODEL in mock_fb_chain.call_args_list[1][0][0]
            assert FLASH_LITE_MODEL in mock_fb_chain.call_args_list[2][0][0]
            assert solver.last_model_used == FLASH_LITE_MODEL

        # 5. Auto-Failover: gemini-2.5-pro Timeout -> seamlessly switches to gemini-2.5-flash!
        with patch("requests.post", side_effect=[req_lib.exceptions.Timeout("Read timed out"), mock_ok]) as mock_fb_to:
            ok, ans = solver.solve("សរសេរកូដ HTML កម្មវិធីគណនា", chat_id=8801, is_code_request=True)
            assert ok is True
            assert mock_fb_to.call_count == 2
            assert PRO_MODEL in mock_fb_to.call_args_list[0][0][0]
            assert FLASH_MODEL in mock_fb_to.call_args_list[1][0][0]
            assert mock_fb_to.call_args_list[1][1]["json"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
            assert solver.last_model_used == FLASH_MODEL

        # 6. Verify /model Inline Keyboard (3 buttons) + callback_query persistence + manual override
        bot = TelegramBot(token="fake_token")
        bot.solver.model_pref_store = ModelPreferenceStore(storage_path=pref_path)
        sent_msgs = []
        edited_msgs = []
        answered_cqs = []
        bot.send_message = lambda cid, txt, **kw: (sent_msgs.append((cid, txt, kw)) or True)
        bot.edit_message_text = lambda **kw: (edited_msgs.append(kw) or True)
        bot.answer_callback_query = lambda cqid, **kw: (answered_cqs.append((cqid, kw)) or True)

        # 6a. /model sends 3 exact buttons with Auto active by default
        bot.handle_update({"message": {"chat": {"id": 8802}, "message_id": 10, "text": "/model"}})
        assert len(sent_msgs) == 1
        kb = sent_msgs[0][2]["reply_markup"]["inline_keyboard"]
        assert len(kb) == 3
        assert "🤖 Auto (ប្ដូរ Flash/Pro ស្វ័យប្រវត្តិ)" in kb[0][0]["text"]
        assert "✅" in kb[0][0]["text"]
        assert "⚡ Gemini 2.5 Flash (លឿន)" in kb[1][0]["text"]
        assert "🧠 Gemini 2.5 Pro (ឆ្លាតខ្លាំង)" in kb[2][0]["text"]

        # 6b. Click "🧠 Gemini 2.5 Pro" callback -> saves 'pro', edits message, answers callback
        bot.handle_update({
            "callback_query": {
                "id": "cq_1",
                "data": "set_model:pro",
                "message": {"chat": {"id": 8802}, "message_id": 11}
            }
        })
        assert len(answered_cqs) == 1 and answered_cqs[0][0] == "cq_1"
        assert len(edited_msgs) == 1
        assert bot.solver.model_pref_store.get_mode(8802) == "pro"
        # Verify reloaded store persists 'pro'
        reloaded = ModelPreferenceStore(storage_path=pref_path)
        assert reloaded.get_mode(8802) == "pro"
        # Verify resolve_models respects 'pro' override even for casual chat, with Flash fallback
        pro_models = bot.solver.resolve_models(prompt="សួស្តី", chat_id=8802)
        assert pro_models[0] == PRO_MODEL and pro_models[1] == FLASH_MODEL

        # 6c. Click "⚡ Gemini 2.5 Flash" callback -> saves 'flash' & overrides even math questions
        bot.handle_update({
            "callback_query": {
                "id": "cq_2",
                "data": "set_model:flash",
                "message": {"chat": {"id": 8802}, "message_id": 11}
            }
        })
        assert bot.solver.model_pref_store.get_mode(8802) == "flash"
        flash_models = bot.solver.resolve_models(prompt="ដោះស្រាយលំហាត់គណិត", chat_id=8802)
        assert flash_models[0] == FLASH_MODEL

    print("✓ Smart Dual-Model Routing, Auto-Fallback & /model Inline Keyboard tests passed.")


def test_gemini_live_miniapp_and_typewriter_streaming():
    print("Testing /live Command, /api/live-token Ephemeral Token, /live Mini App UI & 700ms Typewriter Text Streaming...")
    import re
    from unittest.mock import patch, MagicMock
    from live_service import create_live_ephemeral_token, get_gemini_live_html
    from api.index import handler as ApiHandler

    # 1. Test /live command sends Inline Keyboard web_app button -> https://<VERCEL_DOMAIN>/live
    bot = TelegramBot(token="fake_token")
    sent_msgs = []
    bot.send_message = lambda cid, txt, **kw: (sent_msgs.append((cid, txt, kw)) or True)
    bot.handle_update({"message": {"chat": {"id": 9101}, "message_id": 1, "text": "/live"}})
    assert len(sent_msgs) == 1
    kb = sent_msgs[0][2]["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["text"] == "🎙️ ចាប់ផ្ដើម Gemini Live"
    assert kb[0][0]["web_app"]["url"].endswith("/live")
    assert kb[0][0]["web_app"]["url"].startswith("https://")

    # 2. Test /api/live-token creates short-lived Ephemeral Token via v1alpha/auth_tokens without exposing raw API key
    mock_tok_resp = MagicMock()
    mock_tok_resp.status_code = 200
    mock_tok_resp.json.return_value = {"name": "auth_tokens/ephemeral_secret_xyz987"}
    with patch("requests.post", return_value=mock_tok_resp) as mock_tok_post:
        code, tok_data = create_live_ephemeral_token(api_key="AIza_RAW_PRIVATE_KEY")
        assert code == 200
        assert tok_data["ok"] is True
        assert tok_data["ephemeral"] is True
        assert tok_data["token"] == "auth_tokens/ephemeral_secret_xyz987"
        assert "AIza_RAW_PRIVATE_KEY" not in tok_data["token"]
        assert "BidiGenerateContentConstrained" in tok_data["wsUrl"]
        assert "v1alpha/auth_tokens" in mock_tok_post.call_args[0][0]

    # 3. Test /live HTML page features & api/index.py routes (/live and /api/live-token)
    live_html = get_gemini_live_html()
    assert "https://telegram.org/js/telegram-web-app.js" in live_html
    assert "live-orb" in live_html
    # Audit 1: Strictly NO slow MediaRecorder, Web Speech API, or googleSearch in /live
    assert "MediaRecorder" not in live_html
    assert "SpeechRecognition" not in live_html and "webkitSpeechRecognition" not in live_html
    assert "googleSearch" not in live_html
    # Audit 2: Sub-Second Audio Streaming (80ms = 1280 samples @ 16kHz, 300ms END_SENSITIVITY_HIGH VAD, nextStartTime 24kHz)
    assert "AudioWorkletProcessor" in live_html and "AudioWorkletNode" in live_html
    assert "this.chunkSize = 1280" in live_html  # 80ms @ 16kHz (within 60ms-100ms window)
    assert "audio/pcm;rate=16000" in live_html
    assert "24000" in live_html and "nextStartTime" in live_html
    assert "endOfSpeechSensitivity: 'END_SENSITIVITY_HIGH'" in live_html
    assert "silenceDurationMs: 300" in live_html
    assert "thinkingBudget: 0" in live_html  # Zero thinking delay in Live Mode
    assert "image/jpeg', 0.5" in live_html and 'height="480"' in live_html  # 480px JPEG quality 0.5
    assert "Promise.all" in live_html
    # Audit 3: Hyper-Realistic Emotional Persona in /live WebSocket setup & Live Voice
    assert "អ្នកមិនមែនជា AI ឬមនុស្សយន្តទេ" in live_html
    assert "ប្រច័ណ្ឌ" in live_html and "ងរង៉ក់" in live_html and "ដៀមដាម, ឌឺដង" in live_html
    assert "ទៅលួចនិយាយជាមួយអ្នកណា?" in live_html
    # Audit 4: Live Latency & Mode Badge on /live screen
    assert "⚡ Direct WS | Latency:" in live_html and 'id="latency-badge"' in live_html
    assert "Aoede" in live_html and "Kore" in live_html and "Puck" in live_html and "Fenrir" in live_html
    assert "interrupted" in live_html and "stopAiPlayback" in live_html
    assert "កំពុងភ្ជាប់..." in live_html
    assert "កំពុងស្ដាប់..." in live_html
    assert "កំពុងនិយាយ..." in live_html
    assert "Microphone Permission" in live_html
    assert not re.search(r'[\u0E00-\u0E7F]', live_html), "Strictly zero Thai characters allowed in /live UI"

    # Verify api/index.py GET /live route returns 200 HTML
    class MockLiveReqHandler(ApiHandler):
        def __init__(self, path):
            self.path = path
            self.headers = {}
            self.wfile = io.BytesIO()
            self.status_code = None
        def send_response(self, code, message=None):
            self.status_code = code
        def send_header(self, k, v):
            pass
        def end_headers(self):
            pass

    h_live = MockLiveReqHandler("/api/index?route=live")
    h_live.do_GET()
    assert h_live.status_code == 200
    assert b"telegram-web-app.js" in h_live.wfile.getvalue()

    with patch("api.index.create_live_ephemeral_token", return_value=(200, {"ok": True, "token": "auth_tokens/test_1"})):
        h_tok = MockLiveReqHandler("/api/index?route=live-token")
        h_tok.do_POST()
        assert h_tok.status_code == 200
        assert b"auth_tokens/test_1" in h_tok.wfile.getvalue()

    # 4. Test Live Text Streaming (generateContentStream + 700ms Typewriter "▌" cursor -> final clean edit)
    stream_bot = TelegramBot(token="fake_token")
    edits = []
    initial_sends = []
    stream_bot.send_message_with_id = lambda chat_id, text, **kw: (initial_sends.append((chat_id, text)) or 777)
    stream_bot.edit_message_text = lambda **kw: (edits.append(kw) or True)

    sse_lines = [
        'data: {"candidates": [{"content": {"parts": [{"text": "ជំហានទី ១៖ ពន្យល់មេរៀន "}]}}]}'.encode("utf-8"),
        'data: {"candidates": [{"content": {"parts": [{"text": "និងសរសេរកូដពេញលេញ។"}]}}]}'.encode("utf-8"),
        b'data: [DONE]'
    ]
    mock_sse_resp = MagicMock()
    mock_sse_resp.status_code = 200
    mock_sse_resp.encoding = "ISO-8859-1"  # Simulate default requests encoding for text/event-stream without charset
    mock_sse_resp.iter_lines.return_value = sse_lines

    # Also verify _repair_utf8_mojibake heals any previously stored Latin-1 mojibake
    from gemini_solver import clean_unwanted_thai as clean_solver_kh
    corrupted_kh = "សួស្ដី! ហាយ មកពីណាហ្នឹង?".encode("utf-8").decode("latin-1")
    assert clean_solver_kh(corrupted_kh) == "សួស្ដី! ហាយ មកពីណាហ្នឹង?"

    # Use interval_sec=0.0 so both SSE chunks trigger typewriter editMessageText in unit test
    with patch("requests.post", return_value=mock_sse_resp) as mock_stream_post:
        ok, final_ans, msg_id = stream_bot.stream_text_with_typewriter(
            chat_id=9102,
            reply_to_message_id=5,
            prompt="ពន្យល់មេរៀន",
            interval_sec=0.0,
            force_stream=True
        )
        assert ok is True
        assert msg_id == 777
        assert ":streamGenerateContent?alt=sse" in mock_stream_post.call_args[0][0]
        # Initial message sent was "▌"
        assert initial_sends == [(9102, "▌")]
        # Intermediate typewriter edits ended with " ▌"
        assert any(e["text"].endswith(" ▌") for e in edits[:-1])
        # Final edit removed "▌" completely
        assert not edits[-1]["text"].endswith("▌")
        assert "ជំហានទី ១៖ ពន្យល់មេរៀន និងសរសេរកូដពេញលេញ។" == edits[-1]["text"]

    # 5. Test 30-Minute Open-Meteo Weather Cache (avoids repeated HTTP calls)
    from weather_service import fetch_open_meteo_weather, clear_weather_cache, WEATHER_CACHE_TTL_SEC
    assert WEATHER_CACHE_TTL_SEC == 1800
    clear_weather_cache()
    mock_w_resp = MagicMock()
    mock_w_resp.status_code = 200
    mock_w_resp.json.return_value = {
        "current": {"temperature_2m": 29.5, "relative_humidity_2m": 72, "weather_code": 1},
        "hourly": {"time": [], "precipitation_probability": []},
        "daily": {"time": ["2026-11-30"], "weather_code": [1], "temperature_2m_max": [32], "temperature_2m_min": [24], "precipitation_probability_max": [15], "precipitation_sum": [0]}
    }
    with patch("requests.get", return_value=mock_w_resp) as mock_w_get:
        ok1, w1 = fetch_open_meteo_weather(11.5564, 104.9282)
        assert ok1 is True and w1["cached"] is False
        assert mock_w_get.call_count == 1
        # Second call within 30 minutes hits memory cache in 0ms without calling requests.get!
        ok2, w2 = fetch_open_meteo_weather(11.5564, 104.9282)
        assert ok2 is True and w2["cached"] is True
        assert mock_w_get.call_count == 1

    # 6. Test 6-8 Message Context Trimming & Fast System Instruction on Flash + Background Tasks
    from gemini_solver import FAST_HISTORY_LIMIT, run_in_background
    assert 6 <= FAST_HISTORY_LIMIT <= 8
    fast_solver = GeminiSolver(api_key="fake_key")
    for idx in range(10):
        fast_solver.memory.add_turn(9201, f"សំណួរ {idx}", f"ចម្លើយ {idx}")
    trimmed_hist, _ = fast_solver._load_context_parallel(9201, max_history=FAST_HISTORY_LIMIT)
    assert len(trimmed_hist) <= FAST_HISTORY_LIMIT

    bg_flag = []
    t_bg = run_in_background(lambda: bg_flag.append("done"))
    t_bg.join(timeout=2.0)
    assert bg_flag == ["done"]

    # 7. Verify normal chat message ("ដែលខ្លាចពីកាល") outputs direct text reply immediately WITHOUT sending "▌"
    direct_bot = TelegramBot(token="fake_token")
    direct_sent = []
    direct_bot.send_chat_action = lambda cid, act: None
    direct_bot.send_message = lambda cid, txt, **kw: (direct_sent.append(txt) or True)
    mock_direct_resp = MagicMock()
    mock_direct_resp.status_code = 200
    mock_direct_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "ឆឹស! អត់ដែលខ្លាចផង សួរធ្វើអីហ្នឹង?"}]}}]
    }
    with patch("requests.post", return_value=mock_direct_resp):
        direct_bot.handle_update({"message": {"chat": {"id": 9202}, "message_id": 88, "text": "ដែលខ្លាចពីកាល"}})
    assert len(direct_sent) == 1
    assert "▌" not in direct_sent[0]
    assert "ឆឹស! អត់ដែលខ្លាចផង" in direct_sent[0]

    print("✓ Gemini Live Mini App (/live), Ephemeral Token (/api/live-token) & Ultra-Low Latency Optimizations passed.")


def test_auto_language_mirroring_and_multilang_tts():
    print("Testing Auto Language Mirroring (km, en, zh, ja, ko, th, vi, fr), Opposite-Gender Edge TTS & UTF-8 Safety...")
    from unittest.mock import patch, MagicMock
    from voice_service import select_opposite_gender_voice, detect_language, normalize_lang_code
    from gemini_solver import FAST_CHAT_SYSTEM_INSTRUCTION
    from live_service import get_gemini_live_html

    # 1. Verify Global & Fast System Instructions enforce Strict Language Mirroring
    assert "Strict Language Mirroring" in SYSTEM_INSTRUCTION
    assert "ភាសាបរទេសនោះដូចគ្នា ១០០%" in SYSTEM_INSTRUCTION
    assert "STRICT LANGUAGE MIRRORING" in FAST_CHAT_SYSTEM_INSTRUCTION
    live_html = get_gemini_live_html()
    assert "STRICT REAL-TIME LANGUAGE MIRRORING" in live_html

    # 2. Verify Opposite-Gender Edge TTS across all 8 required languages + fallback
    # Male speaker -> Female AI voices
    assert select_opposite_gender_voice("male", "km") == "km-KH-SreymomNeural"
    assert select_opposite_gender_voice("male", "en") == "en-US-AvaNeural"
    assert select_opposite_gender_voice("male", "zh") == "zh-CN-XiaoxiaoNeural"
    assert select_opposite_gender_voice("male", "ja") == "ja-JP-NanamiNeural"
    assert select_opposite_gender_voice("male", "ko") == "ko-KR-SunHiNeural"
    assert select_opposite_gender_voice("male", "th") == "th-TH-PremwadeeNeural"
    assert select_opposite_gender_voice("male", "vi") == "vi-VN-HoaiMyNeural"
    assert select_opposite_gender_voice("male", "fr") == "fr-FR-DeniseNeural"
    assert select_opposite_gender_voice("male", "zz") == "en-US-AvaNeural"

    # Female speaker -> Male AI voices
    assert select_opposite_gender_voice("female", "km") == "km-KH-PisethNeural"
    assert select_opposite_gender_voice("female", "en") == "en-US-AndrewNeural"
    assert select_opposite_gender_voice("female", "zh") == "zh-CN-YunxiNeural"
    assert select_opposite_gender_voice("female", "ja") == "ja-JP-KeitaNeural"
    assert select_opposite_gender_voice("female", "ko") == "ko-KR-InJoonNeural"
    assert select_opposite_gender_voice("female", "th") == "th-TH-NiwatNeural"
    assert select_opposite_gender_voice("female", "vi") == "vi-VN-NamMinhNeural"
    assert select_opposite_gender_voice("female", "fr") == "fr-FR-HenriNeural"
    assert select_opposite_gender_voice("female", "zz") == "en-US-AndrewNeural"

    # 3. Verify script & language detection for Khmer, Korean, Thai, Japanese, Chinese, Vietnamese, French
    assert detect_language("សួស្តីបង") == "km"
    assert detect_language("안녕하세요 반가워요") == "ko"
    assert detect_language("สวัสดีครับ วันนี้เป็นยังไงบ้าง") == "th"
    assert detect_language("こんにちは、元気ですか") == "ja"
    assert detect_language("你好，今天怎么样") == "zh"
    assert detect_language("Xin chào, hôm nay bạn thế nào?") == "vi"
    assert detect_language("Bonjour, comment allez-vous?") == "fr"

    # 4. Verify solve_voice_live supports Korean, Thai, Vietnamese, French ISO 639-1 codes & UTF-8 safety
    solver = GeminiSolver(api_key="fake_key")
    for test_lang, test_gender, sample_reply in [
        ("ko", "female", "어머 진짜요? 밥은 먹었어요?"),
        ("th", "male", "อ๋อเหรอคะ? แล้วกินข้าวหรือยังคะ?"),
        ("vi", "male", "Ồ thậtเหรอ? Thế ăn cơm chưa?"),
        ("fr", "female", "Ah bon ? Et tu fais quoi maintenant ?"),
    ]:
        mock_v_resp = MagicMock()
        mock_v_resp.status_code = 200
        mock_v_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "speaker_gender": test_gender,
                            "language": test_lang,
                            "emotion": "curious",
                            "transcript": sample_reply,
                            "reply_text": sample_reply
                        }, ensure_ascii=False)
                    }]
                }
            }]
        }
        with patch("requests.post", return_value=mock_v_resp):
            ok, meta = solver.solve_voice_live(b"FAKE_AUDIO", chat_id=9501)
            assert ok is True
            assert meta["language"] == test_lang
            assert meta["speaker_gender"] == test_gender
            if test_lang == "th":
                # Genuine Thai conversation preserves Thai script!
                assert "กินข้าว" in meta["reply_text"]

    print("✓ Auto Language Mirroring, 8-Language Opposite-Gender Edge TTS & UTF-8 Safety passed.")


def test_fullstack_ultra_fast_optimization():
    print("Testing Full-Stack Ultra-Fast Optimization (Cold Start, SIN1, Caches, Parallel IO, Deferred Stream, SSE)...")
    import io
    import subprocess
    from unittest.mock import MagicMock, patch
    import api.index as api_index
    import bot_core
    import live_service
    import weather_service
    from gemini_solver import (
        GeminiSolver,
        FAST_HISTORY_LIMIT,
        flush_background_tasks,
        _MEMORY_TTL_CACHE,
        _MODEL_PREF_TTL_CACHE,
    )

    # 1. Verify vercel.json targets Singapore (sin1) & /api/chat-stream rewrite
    vercel_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vercel.json")
    with open(vercel_path, "r", encoding="utf-8") as vf:
        vcfg = json.load(vf)
    assert vcfg.get("regions") == ["sin1"], vcfg
    rewrites = vcfg.get("rewrites") or []
    assert any(
        r.get("source") == "/api/chat-stream" and r.get("destination") == "/api/index?route=chat-stream"
        for r in rewrites
    ), rewrites

    # 2. Verify fresh cold-start of api.index + bot_core + casual chat does NOT import heavy libs
    cold_script = (
        "import sys, api.index, bot_core\n"
        "bot = bot_core.TelegramBot(token='t')\n"
        "bot.send_message = lambda *a, **kw: True\n"
        "bot.solver.solve = lambda **kw: (True, 'អរគុណ!')\n"
        "bot.solver.maybe_reflect_async = lambda *a, **kw: None\n"
        "bot.handle_update({'message': {'chat': {'id': 7711}, 'message_id': 1, 'text': 'សួស្តី'}})\n"
        "heavy = [m for m in ('PIL','edge_tts','pytubefix','renderer','voice_service','video_service','preview_service','media_gen_service','weather_service','live_service') if m in sys.modules]\n"
        "assert not heavy, f'Unexpected heavy imports: {heavy}'\n"
        "print('COLD_START_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", cold_script],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "COLD_START_OK" in proc.stdout

    # Helper to execute api.index.handler against raw HTTP bytes
    class _BytesSocket:
        def __init__(self, raw_req: bytes):
            self._rfile = io.BytesIO(raw_req)
            self.wfile = io.BytesIO()

        def makefile(self, mode: str, *args, **kwargs):
            if "r" in mode:
                return self._rfile
            return self.wfile

        def sendall(self, data: bytes):
            self.wfile.write(data)

        def close(self):
            pass

    def _run_http(raw_req: bytes) -> str:
        sock = _BytesSocket(raw_req)
        api_index.handler(sock, ("127.0.0.1", 12345), None)
        return sock.wfile.getvalue().decode("utf-8", errors="replace")

    # 3. Verify GET / region=sin1 & GET /live Cache-Control + <head> pre-fetch
    resp_root = _run_http(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert "200 OK" in resp_root and '"region": "sin1"' in resp_root

    resp_live = _run_http(b"GET /live HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert "200 OK" in resp_live
    assert "public, max-age=3600, stale-while-revalidate=86400" in resp_live
    assert "window.__LIVE_TOKEN_PROMISE__" in resp_live
    live_html = live_service.get_gemini_live_html()
    head_part = live_html.split("</head>", 1)[0]
    assert "window.__LIVE_TOKEN_PROMISE__" in head_part
    assert "/api/live-token" in head_part

    # 4. Verify POST /api/chat-stream SSE UTF-8 streaming
    mock_sse = MagicMock()
    mock_sse.status_code = 200
    mock_sse.iter_lines.return_value = [
        'data: {"candidates":[{"content":{"parts":[{"text":"សួស្តី"}]}}]}',
        'data: {"candidates":[{"content":{"parts":[{"text":" បង!"}]}}]}',
    ]
    sse_payload = json.dumps({"prompt": "សួស្តី", "chat_id": 9901}, ensure_ascii=False).encode("utf-8")
    sse_req = (
        f"POST /api/chat-stream HTTP/1.1\r\n"
        f"Host: localhost\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(sse_payload)}\r\n\r\n"
    ).encode("utf-8") + sse_payload
    with patch("requests.post", return_value=mock_sse):
        resp_sse = _run_http(sse_req)
    assert "200 OK" in resp_sse
    assert "text/event-stream; charset=utf-8" in resp_sse
    assert "សួស្តី បង!" in resp_sse
    assert "data: [DONE]" in resp_sse

    # 5. Verify FAST_HISTORY_LIMIT == 8 (4 turns), compact maxOutputTokens=512, parallel context, & non-blocking persistence
    assert FAST_HISTORY_LIMIT == 8
    _MEMORY_TTL_CACHE.clear()
    _MODEL_PREF_TTL_CACHE.clear()
    solver = GeminiSolver(api_key="fake_key")
    chat_id = 9902
    solver.memory.clear(chat_id)
    for idx in range(6):
        solver.memory.append_in_memory(chat_id, f"Q{idx}", f"A{idx}")  # 12 messages total

    mode, hist, persona_block = solver._load_all_context_parallel(chat_id)
    assert mode in ("auto", "flash", "pro")
    assert len(hist) == 12

    mock_fast_ok = MagicMock()
    mock_fast_ok.status_code = 200
    mock_fast_ok.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "ហ៊ើយ និយាយលឿនណាស់!"}]}}]
    }
    with patch("requests.post", return_value=mock_fast_ok) as mock_fast_post:
        ok_f, ans_f = solver.solve("សួស្តី", chat_id=chat_id, is_code_request=False)
        assert ok_f is True
        assert "លឿន" in ans_f
        posted = mock_fast_post.call_args.kwargs["json"]
        # 8 recent history messages (4 turns) + 1 new user prompt = 9 contents max
        assert len(posted["contents"]) == 9, len(posted["contents"])
        assert posted["generationConfig"]["maxOutputTokens"] == 512
        assert posted["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 0

    # Background non-blocking turn write -> instant RAM + async persist + flush
    solver.memory.clear(chat_id)
    with patch("requests.post", return_value=mock_fast_ok):
        solver._record_turn_nonblocking(chat_id, "សួរភ្លាម", "ឆ្លើយភ្លាម", force_bg=True)
        # RAM is updated instantaneously with 0ms wait
        immediate_hist = solver.memory.get_history(chat_id)
        assert len(immediate_hist) == 2
        flush_background_tasks(timeout=2.5)

    # 6. Verify HomeLocationStore 30-min TTL cache avoids repeated file/KV reads across instances
    weather_service.clear_weather_cache()
    loc_store = weather_service.HomeLocationStore()
    loc_store.save_home_location(9903, 11.5564, 104.9282, "ភ្នំពេញ")
    loc_store2 = weather_service.HomeLocationStore()
    with patch.object(loc_store2, "_kv_get", side_effect=AssertionError("Should hit TTL cache")):
        cached_loc = loc_store2.get_home_location(9903)
        assert cached_loc and cached_loc["formatted_address"] == "ភ្នំពេញ"

    # 7. Verify defer_initial_send=True (~60-80 initial chars, ~0.9s interval) on long essays & Pro streaming
    bot = bot_core.TelegramBot(token="test_tok")
    sent_payloads = []
    edited_payloads = []

    def _side_effect_stream(*args, **kwargs):
        url = args[0] if args else kwargs.get("url", "")
        if "streamGenerateContent" in url:
            r = MagicMock()
            r.status_code = 200
            r.iter_lines.return_value = [
                'data: {"candidates":[{"content":{"parts":[{"text":"សេចក្ដីផ្ដើម៖ គុណមាតាបិតាគឺជាប្រភពនៃក្ដីស្រឡាញ់ដ៏ធំធេងបំផុតក្នុងលោកនេះ"}]}}]}',
                'data: {"candidates":[{"content":{"parts":[{"text":" មិនអាចកាត់ថ្លៃបានឡើយ។"}]}}]}',
            ]
            return r
        if "sendMessage" in url:
            sent_payloads.append(kwargs.get("json", {}).get("text", ""))
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"ok": True, "result": {"message_id": 555}}
            return r
        if "editMessageText" in url:
            edited_payloads.append(kwargs.get("json", {}).get("text", ""))
            r = MagicMock()
            r.status_code = 200
            return r
        r = MagicMock()
        r.status_code = 200
        return r

    with patch("requests.post", side_effect=_side_effect_stream):
        bot.handle_update({
            "message": {
                "chat": {"id": 9904},
                "message_id": 10,
                "text": "សូមជួយសរសេរតែងសេចក្ដីអំពីគុណមាតាបិតា"
            }
        })
    assert sent_payloads, "Expected ~60-80 char initial message to be sent"
    assert sent_payloads[0] != "▌", f"Lonely cursor bubble detected: {sent_payloads}"
    assert len(sent_payloads[0]) >= 65 and "សេចក្ដីផ្ដើម" in sent_payloads[0]
    assert edited_payloads and not edited_payloads[-1].endswith("▌"), edited_payloads

    # 8. Verify < 0.3s Cold Start, Global Keep-Alive Session, Upstash `/pipeline` 1-req read, 60s KEY_COOLDOWN, & Simultaneous Send+Save
    import subprocess
    import time
    from http_client import get_http_session
    from gemini_solver import clear_key_cooldowns, is_key_in_cooldown, mark_key_cooldown

    cold_probe = (
        "import sys, time, http.server, requests\n"
        "t0 = time.perf_counter()\n"
        "import api.webhook, bot_core\n"
        "dt = time.perf_counter() - t0\n"
        "lazy_mods = {'gemini_solver','persona_service','proactive_service','edge_tts','PIL','pytubefix','weather_service','health_service','prompts.khmer_essay','voice_clone','voice_clone_service'}\n"
        "loaded = lazy_mods.intersection(sys.modules.keys())\n"
        "assert not loaded, f'Eagerly loaded on cold start: {loaded}'\n"
        "assert dt < 0.3, f'Cold start exceeded 0.3s: {dt:.3f}s'\n"
        "print(f'COLD_START_MS={dt*1000:.1f}')\n"
    )
    cp = subprocess.run([sys.executable, "-c", cold_probe], cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True)
    assert cp.returncode == 0 and "COLD_START_MS=" in cp.stdout, f"{cp.stdout}\n{cp.stderr}"

    # Global Keep-Alive Session singleton
    s1 = get_http_session()
    s2 = get_http_session()
    assert s1 is s2 and s1.headers.get("Connection") == "keep-alive"

    # Single-RTT Upstash Redis `/pipeline` read (1 HTTP POST fetches chat_mem + model_pref + evolving_persona)
    _MEMORY_TTL_CACHE.clear()
    _MODEL_PREF_TTL_CACHE.clear()
    pipe_calls = []
    def _fake_pipe_post(url, **kw):
        pipe_calls.append((url, kw))
        r = MagicMock(status_code=200)
        r.json.return_value = [
            {"result": json.dumps([{"role": "user", "parts": [{"text": "Hi"}]}, {"role": "model", "parts": [{"text": "Hello ❤️"}]}])},
            {"result": "flash"},
            {"result": json.dumps({"mood": "សប្បាយ", "relationship_level": 5})},
        ]
        return r

    with patch.dict(os.environ, {"UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io", "UPSTASH_REDIS_REST_TOKEN": "tok_pipe"}, clear=False), \
         patch("requests.post", side_effect=_fake_pipe_post):
        pipe_solver = GeminiSolver(api_key="k1")
        pipe_solver.memory._cache.pop("778899", None)
        pipe_solver.model_pref_store._cache.pop("778899", None)
        pipe_solver.persona_store._cache.pop("778899", None)
        p_mode, p_hist, p_pers = pipe_solver.prefetch_user_context(778899)
    assert len(pipe_calls) == 1 and pipe_calls[0][0].endswith("/pipeline"), pipe_calls
    assert p_mode == "flash" and len(p_hist) == 2 and "សប្បាយ" in p_pers

    # 60s KEY_COOLDOWN skips 429/503 keys immediately on subsequent requests
    clear_key_cooldowns()
    tried_keys = []
    def _fake_cooldown_post(url, **kw):
        k_used = kw["headers"]["x-goog-api-key"]
        tried_keys.append(k_used)
        r = MagicMock()
        if k_used == "bad_key_429":
            r.status_code = 429
            r.text = "Resource exhausted"
            return r
        r.status_code = 200
        r.json.return_value = {"candidates": [{"content": {"parts": [{"text": "ឆ្លើយភ្លាមៗ!"}]}}]}
        return r

    with patch.dict(os.environ, {"GEMINI_API_KEYS": "bad_key_429,good_key_2", "GEMINI_API_KEY": ""}, clear=False), \
         patch("requests.post", side_effect=_fake_cooldown_post):
        cd_solver = GeminiSolver()
        ok_cd1, _ = cd_solver.solve("សួស្តី", chat_id=9905)
        assert ok_cd1 and is_key_in_cooldown("bad_key_429")
        tried_keys.clear()
        # Next call MUST skip `bad_key_429` completely for 60s and hit `good_key_2` on the very first try!
        ok_cd2, _ = cd_solver.solve("ម៉េចហើយ?", chat_id=9905)
        assert ok_cd2 and tried_keys == ["good_key_2"], tried_keys
    clear_key_cooldowns()

    # Simultaneous Send-and-Save: `sendMessage` & Redis `persist_turn_sync` + `register_active_chat` run concurrently & finish before return
    par_bot = bot_core.TelegramBot(token="par_tok")
    par_bot._force_parallel_send_save = True
    events_log = []
    par_bot.solver.prefetch_user_context = lambda cid: ("flash", [], "")
    par_bot.solver.resolve_models = lambda **kw: ["gemini-2.5-flash"]
    par_bot.send_message = lambda cid, txt, **kw: (time.sleep(0.05) or events_log.append("sent_telegram") or True)
    par_bot.solver.persist_turn_sync = lambda cid: (time.sleep(0.05) or events_log.append("saved_history"))
    par_bot.autochat_store = MagicMock()
    par_bot.autochat_store.register_active_chat = lambda **kw: events_log.append("registered_user")

    with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "par_tok"}, clear=False), \
         patch.object(type(par_bot.solver), "solve", return_value=(True, "តបលឿនដូចផ្លេកបន្ទោរ ⚡")):
        t_par = time.perf_counter()
        par_bot.handle_update({"message": {"chat": {"id": 9906}, "from": {"first_name": "Dara"}, "message_id": 1, "text": "ហាយ"}})
        dt_par = time.perf_counter() - t_par
    assert {"sent_telegram", "saved_history", "registered_user"}.issubset(set(events_log)), events_log
    assert dt_par < 0.095, f"Expected parallel send+save (<95ms vs 100ms sequential), got {dt_par*1000:.1f}ms"

    print("✓ Full-Stack Ultra-Fast Optimization tests passed (<0.3s Cold Start, Session Keep-Alive, Upstash /pipeline, Parallel Send+Save, 8-msg context, 60s KEY_COOLDOWN & 0.9s Pro SSE).")


def test_complete_upgrade_suite():
    print("Testing Multi-Key Rotation, UTF-8 Headers, Proactive Daily Care (/autochat), Khmer Essays (/essay), & Health PPG (/health)...")
    import io
    import re
    import tempfile
    import subprocess
    import threading
    from unittest.mock import MagicMock, patch
    import api.index as api_index
    import bot_core
    import proactive_service
    import health_service
    from prompts.khmer_essay import (
        KHMER_ESSAY_STRUCTURES,
        GRADE_LITERATURE_CORPUS,
        parse_essay_intent,
        build_essay_prompt,
    )
    from gemini_solver import (
        GeminiSolver,
        ChatMemory,
        get_gemini_api_keys,
        get_next_gemini_api_key,
        selectBestModel,
    )

    # 1. Verify GEMINI_API_KEYS rotation + 429 key-failover + Content-Type charset=utf-8
    with patch.dict(os.environ, {"GEMINI_API_KEYS": "key_alpha, key_beta", "GEMINI_API_KEY": ""}, clear=False):
        keys = get_gemini_api_keys()
        assert keys == ["key_alpha", "key_beta"], keys
        k_a = get_next_gemini_api_key()
        k_b = get_next_gemini_api_key()
        assert k_a != k_b and {k_a, k_b} == {"key_alpha", "key_beta"}

        solver = GeminiSolver()
        mock_429 = MagicMock(status_code=429, text="quota exceeded")
        mock_ok = MagicMock(status_code=200)
        mock_ok.json.return_value = {"candidates": [{"content": {"parts": [{"text": "តបដោយជោគជ័យ!"}]}}]}
        called_urls = []
        main_tid = threading.get_ident()

        def _rot_post(url, **kwargs):
            if threading.get_ident() != main_tid:
                bg_resp = MagicMock(status_code=200)
                bg_resp.json.return_value = {}
                return bg_resp
            called_urls.append(url)
            if len(called_urls) == 1:
                return mock_429
            return mock_ok

        with patch("requests.post", side_effect=_rot_post):
            ok_rot, ans_rot = solver.solve("សួស្តី", chat_id=10101)
            assert ok_rot is True and "ជោគជ័យ" in ans_rot
            assert len(called_urls) == 2
            assert called_urls[0] != called_urls[1]

    # Verify Telegram JSON UTF-8 header on send_message
    bot = bot_core.TelegramBot(token="test_tok")
    with patch("requests.post", return_value=MagicMock(status_code=200)) as mock_tg:
        bot.send_message(10102, "សួស្តី ❤️")
        assert mock_tg.called
        assert mock_tg.call_args.kwargs.get("headers", {}).get("Content-Type") == "application/json; charset=utf-8"

    # 2. Verify vercel.json has NO crons (Vercel Hobby safe) & GitHub Actions workflow has all 3 daily schedules
    vercel_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vercel.json")
    with open(vercel_path, "r", encoding="utf-8") as vf:
        vcfg = json.load(vf)
    assert "crons" not in vcfg, f"vercel.json must not contain crons for Hobby plan: {vcfg}"
    assert vcfg.get("regions") == ["sin1"]
    rewrites = vcfg.get("rewrites") or []
    assert any(r.get("source") == "/api/proactive" for r in rewrites)
    assert any(r.get("source") == "/health-check" for r in rewrites)

    wf_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github", "workflows", "daily-care.yml")
    assert os.path.exists(wf_path), "Missing .github/workflows/daily-care.yml"
    with open(wf_path, "r", encoding="utf-8") as wf:
        wf_text = wf.read()
    assert "0 0 * * *" in wf_text and "0 4 * * *" in wf_text and "0 15 * * *" in wf_text
    assert "workflow_dispatch" in wf_text and "secrets.BOT_URL" in wf_text
    assert "curl -sSL" in wf_text and "HTTP_STATUS:%{http_code}" in wf_text
    assert 'BASE_URL="${CLEAN_URL%/}"' in wf_text or 'BASE_URL="${BOT_URL%/}"' in wf_text
    assert "slot=morning" in wf_text or 'SLOT="morning"' in wf_text
    assert "slot=lunch" in wf_text or 'SLOT="lunch"' in wf_text
    assert "slot=night" in wf_text or 'SLOT="night"' in wf_text

    # Verify widened Cambodia (Asia/Phnom_Penh) windows & explicit slot override regardless of delay
    import datetime as _dt
    _ict = _dt.timezone(_dt.timedelta(hours=7))
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 6, 30, tzinfo=_ict)) == "morning"
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 9, 30, tzinfo=_ict)) == "morning"
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 10, 30, tzinfo=_ict)) == "lunch"
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 13, 30, tzinfo=_ict)) == "lunch"
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 21, 30, tzinfo=_ict)) == "night"
    assert proactive_service.get_cambodia_window_slot(_dt.datetime(2026, 12, 4, 23, 59, tzinfo=_ict)) == "night"
    with patch("proactive_service._get_cambodia_now", return_value=_dt.datetime(2026, 12, 4, 15, 45, tzinfo=_ict)):
        assert proactive_service.determine_proactive_slot("morning") == "morning"
        assert proactive_service.determine_proactive_slot("lunch") == "lunch"
        assert proactive_service.determine_proactive_slot("night") == "night"

    class _BytesSocket:
        def __init__(self, raw_req: bytes):
            self._rfile = io.BytesIO(raw_req)
            self.wfile = io.BytesIO()

        def makefile(self, mode: str, *args, **kwargs):
            return self._rfile if "r" in mode else self.wfile

        def sendall(self, data: bytes):
            self.wfile.write(data)

        def close(self):
            pass

    def _run_http(raw_req: bytes) -> str:
        sock = _BytesSocket(raw_req)
        api_index.handler(sock, ("127.0.0.1", 12346), None)
        return sock.wfile.getvalue().decode("utf-8", errors="replace")

    with tempfile.TemporaryDirectory() as tmpdir:
        ac_path = os.path.join(tmpdir, "ac.json")
        mem_path = os.path.join(tmpdir, "mem.json")
        proactive_service.clear_autochat_cache()
        ac_store = proactive_service.AutoChatStore(storage_path=ac_path)
        mem = ChatMemory(max_messages=20, storage_path=mem_path)

        # Register 2 DB users, opt out user 2 + verify OWNER_CHAT_ID is combined automatically
        ac_store.set_enabled(11001, True)
        ac_store.set_enabled(11002, False)
        with patch.dict(os.environ, {"OWNER_CHAT_ID": "999888"}, clear=False):
            combined_ids = ac_store.get_enabled_chat_ids()
            assert 999888 in combined_ids and 11001 in combined_ids and 11002 not in combined_ids

        # Test all 3 slots + daily deduplication + chat_history sync + Gemini 2.5 Flash caring polish
        tg_posts = []

        def _fake_proactive_post(url, **kwargs):
            tg_posts.append((url, kwargs.get("json"), kwargs.get("headers")))
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"ok": True}
            return r

        with patch.dict(os.environ, {"OWNER_CHAT_ID": ""}, clear=False), \
             patch("requests.post", side_effect=_fake_proactive_post):
            # Default owner fallback `7490981151` + active DB user `11001` = 2 recipients!
            for slot_name in ("morning", "lunch", "night"):
                res = proactive_service.run_proactive_broadcast(
                    slot=slot_name,
                    bot_token="tg_tok",
                    store=ac_store,
                    memory=mem,
                )
                assert res["ok"] is True and res["sent_count"] == 2, res
                assert 7490981151 in res["sent_chat_ids"] and 11001 in res["sent_chat_ids"], res
                assert res["message"] == proactive_service.PROACTIVE_MESSAGES[slot_name]
            # Calling morning again same day -> deduplicated (sent_count == 0, skipped_count == 2)
            dup = proactive_service.run_proactive_broadcast(
                slot="morning",
                bot_token="tg_tok",
                store=ac_store,
                memory=mem,
            )
            assert dup["sent_count"] == 0 and dup["skipped_count"] == 2, dup
            # Calling morning with force=True bypasses same-day dedupe
            forced = proactive_service.run_proactive_broadcast(
                slot="morning",
                force=True,
                bot_token="tg_tok",
                store=ac_store,
                memory=mem,
            )
            assert forced["sent_count"] == 2, forced

        # Verify Flash caring partner polish helper calls gemini-2.5-flash with thinkingBudget=0
        mock_polish = MagicMock(status_code=200)
        mock_polish.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "Good morning ❤️ ក្រោកឡើង ភ្លឺហើយនៅដេកដល់ណាហ្នឹង? ប្រយ័ត្នខ្ញុំងរណា៎!"}]}}]
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": "k1"}, clear=False), \
             patch("requests.post", return_value=mock_polish) as mock_flash_pol:
            polished = proactive_service.generate_caring_proactive_message("morning", force_ai=True)
            assert "Good morning" in polished and "ងរ" in polished
            assert "gemini-2.5-flash" in mock_flash_pol.call_args.args[0]

        assert len(tg_posts) == 8  # 3 slots * 2 recipients + 1 forced morning * 2 recipients
        assert tg_posts[0][2].get("Content-Type") == "application/json; charset=utf-8"
        hist = mem.get_history(11001)
        owner_hist = mem.get_history(7490981151)
        assert any("Good morning" in (h.get("parts") or [{}])[0].get("text", "") for h in hist)
        assert any("Good night" in (h.get("parts") or [{}])[0].get("text", "") for h in hist)
        assert any("Good morning" in (h.get("parts") or [{}])[0].get("text", "") for h in owner_hist)

        # Verify HTTP /api/proactive opens normally when CRON_SECRET is unset, and enforces secret ONLY when set
        ping_calls = []
        with patch.object(api_index, "record_proactive_ping", side_effect=lambda **kw: ping_calls.append(kw) or kw):
            with patch.dict(os.environ, {"CRON_SECRET": ""}, clear=False), \
                 patch.object(api_index, "run_proactive_broadcast", return_value={"ok": True, "slot": "morning", "sent_count": 1}) as mock_open:
                open_ok = _run_http(b"GET /api/proactive?slot=morning HTTP/1.1\r\nHost: localhost\r\n\r\n")
                assert "200 OK" in open_ok and '"sent_count": 1' in open_ok
                mock_open.assert_called_once_with(slot="morning", force=False)
                assert ping_calls and ping_calls[-1]["status"] == "success"

            with patch.dict(os.environ, {"CRON_SECRET": "top_secret_123"}, clear=False):
                unauth = _run_http(b"GET /api/proactive?slot=morning HTTP/1.1\r\nHost: localhost\r\n\r\n")
                assert "401" in unauth
                assert ping_calls[-1]["status"] == "error" and "401" in ping_calls[-1]["detail"]

                with patch.object(api_index, "run_proactive_broadcast", return_value={"ok": True, "slot": "lunch", "sent_count": 1}) as mock_rb:
                    auth_ok = _run_http(
                        b"GET /api/proactive?slot=lunch HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer top_secret_123\r\n\r\n"
                    )
                    assert "200 OK" in auth_ok and '"sent_count": 1' in auth_ok
                    mock_rb.assert_called_once_with(slot="lunch", force=False)

                with patch.object(api_index, "run_proactive_broadcast", return_value={"ok": True, "slot": "night", "sent_count": 0, "skipped_count": 2}) as mock_key_rb:
                    key_ok = _run_http(
                        b"GET /api/proactive?slot=night&key=top_secret_123 HTTP/1.1\r\nHost: localhost\r\n\r\n"
                    )
                    assert "200 OK" in key_ok and '"skipped_count": 2' in key_ok
                    mock_key_rb.assert_called_once_with(slot="night", force=False)
                    assert ping_calls[-1]["status"] == "skipped" and ping_calls[-1]["slot"] == "night"

        # Verify /autochat, /myid, and /testcare commands
        bot.autochat_store = ac_store
        bot.solver.memory = mem
        sent_ac = []
        bot.send_message = lambda cid, txt, **kw: sent_ac.append((cid, txt, kw.get("reply_markup"))) or True
        bot.handle_update({"message": {"chat": {"id": 11001}, "message_id": 5, "text": "/autochat off"}})
        assert ac_store.is_enabled(11001) is False
        bot.handle_update({"callback_query": {"id": "cq1", "data": "autochat:on", "message": {"chat": {"id": 11001}, "message_id": 5}}})
        assert ac_store.is_enabled(11001) is True

        sent_ac.clear()
        bot.handle_update({"message": {"chat": {"id": 11001}, "message_id": 6, "text": "/myid"}})
        assert sent_ac and "11001" in sent_ac[-1][1] and "លេខសម្គាល់របស់អ្នកគឺ" in sent_ac[-1][1]

        sent_ac.clear()
        bot.handle_update({"message": {"chat": {"id": 11003}, "message_id": 7, "text": "/testcare", "from": {"first_name": "Sokha"}}})
        assert len(sent_ac) == 3
        assert "Good morning" in sent_ac[0][1]
        assert "ហូបបាយហើយឬនៅ" in sent_ac[1][1]
        assert "Good night" in sent_ac[2][1]
        assert "ប្រព័ន្ធបានផ្ញើសារទៅកាន់អ្នកប្រើប្រាស់សកម្មសរុប" in sent_ac[2][1]
        test_hist = mem.get_history(11003)
        assert any("Good night" in (h.get("parts") or [{}])[0].get("text", "") for h in test_hist)

        # Verify ALL-user persistence, Set dedup with OWNER_CHAT_ID, 20/batch delivery, 1 AI call/lang, & 403/400 auto-disable
        batch_store = proactive_service.AutoChatStore(storage_path=os.path.join(tmpdir, "batch_ac.json"))
        batch_mem = ChatMemory(max_messages=20, storage_path=os.path.join(tmpdir, "batch_mem.json"))
        for idx in range(25):
            uid = 20000 + idx
            lang = "en" if idx % 5 == 0 else "km"
            rec = batch_store.register_active_chat(uid, first_name=f"User{idx}", last_language=lang)
            assert rec["proactive_enabled"] is True and rec["last_language"] == lang
        # Opt out 20001 and verify re-registering keeps proactive_enabled == False
        batch_store.set_enabled(20001, False)
        re_rec = batch_store.register_active_chat(20001, first_name="OptOutUser", last_language="km")
        assert re_rec["proactive_enabled"] is False

        ai_calls = []

        def _fake_batch_gen(slot_arg, language="km", **kw):
            ai_calls.append((slot_arg, language))
            return f"[{language.upper()}] {proactive_service.PROACTIVE_MESSAGES_BY_LANG[language][slot_arg]}"

        delivered_log = []

        def _fake_batch_tg(url, **kwargs):
            cid_sent = int(kwargs["json"]["chat_id"])
            delivered_log.append((cid_sent, kwargs["json"]["text"], kwargs["headers"]))
            r = MagicMock()
            if cid_sent == 20002:
                r.status_code = 403
                r.text = "Forbidden: bot was blocked by the user"
                return r
            if cid_sent == 20003:
                r.status_code = 400
                r.text = "Bad Request: chat not found"
                return r
            r.status_code = 200
            r.text = '{"ok":true}'
            r.json.return_value = {"ok": True}
            return r

        # Overlap OWNER_CHAT_ID with 20000 -> must NOT send twice to 20000!
        with patch.dict(os.environ, {"OWNER_CHAT_ID": "20000"}, clear=False), \
             patch("proactive_service.generate_caring_proactive_message", side_effect=_fake_batch_gen), \
             patch("requests.post", side_effect=_fake_batch_tg):
            b_res = proactive_service.run_proactive_broadcast(
                slot="lunch",
                bot_token="tg_tok",
                store=batch_store,
                memory=batch_mem,
                batch_size=20,
                batch_delay_sec=0.0,
            )
        # 25 created - 1 opted-out (20001) = 24 recipients; 2 disabled (20002=403, 20003=400); 22 sent!
        assert b_res["total_active_users"] == 24
        assert b_res["sent_count"] == 22
        assert b_res["disabled_count"] == 2
        assert set(b_res["disabled_chat_ids"]) == {20002, 20003}
        # Set deduplication check: 20000 appeared only ONCE in delivered_log
        assert sum(1 for cid_x, _, _ in delivered_log if cid_x == 20000) == 1
        # Quota check: AI generator ran ONCE per language ("km" + "en" = 2 calls max, NOT 24!)
        assert len(ai_calls) == 2
        # Auto-disabled users now marked False permanently in DB
        assert batch_store.is_enabled(20002) is False
        assert batch_store.is_enabled(20003) is False
        # Language match + chat_history sync for English user (20005) and Khmer user (20004)
        h_en = batch_mem.get_history(20005)
        h_km = batch_mem.get_history(20004)
        assert any("[EN]" in (h.get("parts") or [{}])[0].get("text", "") for h in h_en)
        assert any("[KM]" in (h.get("parts") or [{}])[0].get("text", "") for h in h_km)

        # Verify Redis Set `SADD bot_proactive_users_v2` + Hash `HSET bot_user_profiles_v2`,
        # WRONGTYPE error visibility, private-only guard, /addcare, /carestatus user list, and 403 isolation
        redis_set = set()
        redis_hash = {}
        redis_kv = {}
        simulate_wrongtype = {"active": False}
        blocked_cids = set()

        def _fake_upstash_post(url, **kw):
            if simulate_wrongtype["active"] and ("/sadd/" in url or "/hset/" in url):
                err_r = MagicMock(status_code=400)
                err_r.text = '{"error":"WRONGTYPE Operation against a key holding the wrong kind of value"}'
                err_r.json.return_value = {"error": "WRONGTYPE Operation against a key holding the wrong kind of value"}
                return err_r
            r = MagicMock(status_code=200)
            if "/sadd/bot_proactive_users_v2/" in url:
                cid_s = url.rsplit("/", 1)[-1]
                redis_set.add(cid_s)
                r.json.return_value = {"result": 1}
            elif "/hset/bot_user_profiles_v2/" in url:
                cid_s = url.rsplit("/", 1)[-1]
                raw_d = kw.get("data", b"")
                redis_hash[cid_s] = raw_d.decode("utf-8") if isinstance(raw_d, bytes) else str(raw_d)
                r.json.return_value = {"result": 1}
            elif "/set/" in url:
                k = url.split("/set/", 1)[1]
                raw_d = kw.get("data", b"")
                redis_kv[k] = raw_d.decode("utf-8") if isinstance(raw_d, bytes) else str(raw_d)
                r.json.return_value = {"result": "OK"}
            elif "sendMessage" in url:
                payload_j = kw.get("json") or {}
                if int(payload_j.get("chat_id", 0)) in blocked_cids:
                    r.status_code = 403
                    r.text = '{"ok":false,"description":"Forbidden: bot was blocked by the user"}'
                    r.json.return_value = {"ok": False, "description": "Forbidden: bot was blocked by the user"}
                    return r
                r.json.return_value = {"ok": True}
            else:
                r.json.return_value = {"ok": True}
            return r

        def _fake_upstash_get(url, **kw):
            r = MagicMock(status_code=200)
            if "/smembers/bot_proactive_users_v2" in url:
                r.json.return_value = {"result": sorted(redis_set)}
            elif "/hgetall/bot_user_profiles_v2" in url:
                flat = []
                for hk, hv in sorted(redis_hash.items()):
                    flat.extend([hk, hv])
                r.json.return_value = {"result": flat}
            elif "/get/" in url:
                k = url.split("/get/", 1)[1]
                r.json.return_value = {"result": redis_kv.get(k)}
            else:
                r.json.return_value = {"result": None}
            return r

        proactive_service.clear_autochat_cache()
        with patch.dict(
            os.environ,
            {
                "UPSTASH_REDIS_REST_URL": "https://fake-upstash.upstash.io",
                "UPSTASH_REDIS_REST_TOKEN": "tok_set",
                "OWNER_CHAT_ID": "",
            },
            clear=False,
        ), patch("requests.post", side_effect=_fake_upstash_post), patch("requests.get", side_effect=_fake_upstash_get):
            set_store = proactive_service.AutoChatStore(storage_path=os.path.join(tmpdir, "set_ac.json"))
            set_mem = ChatMemory(max_messages=20, storage_path=os.path.join(tmpdir, "set_mem.json"))
            sc_bot = bot_core.TelegramBot(token="sc_tok")
            sc_bot._force_register_first = True
            sc_bot.autochat_store = set_store
            sc_bot.solver.memory = set_mem
            sc_replies = []
            sc_bot.send_message = lambda cid, txt, **kw: sc_replies.append((cid, txt)) or True

            # 1) Regular user sends `/start` (with username & UI lang="en") -> SADD bot_proactive_users_v2 + HSET bot_user_profiles_v2, keep "km"
            sc_bot.handle_update({"message": {"chat": {"id": 888111, "type": "private"}, "from": {"first_name": "Dara", "username": "dara_study", "language_code": "en"}, "message_id": 1, "text": "/start"}})
            assert "888111" in redis_set and "888111" in redis_hash, (redis_set, redis_hash)
            assert (set_store.get_record(888111) or {}).get("last_language") == "km", set_store.get_record(888111)
            assert (set_store.get_record(888111) or {}).get("username") == "dara_study"

            # 1b) Group chat (-100999888) MUST NOT be added to proactive private user registry
            sc_bot.handle_update({"message": {"chat": {"id": -100999888, "type": "supergroup"}, "from": {"first_name": "Grp"}, "message_id": 10, "text": "/myid"}})
            assert "-100999888" not in redis_set and "-100999888" not in redis_hash

            # 1c) Callback query from private user `999222` registers them before callback action
            sc_bot.answer_callback_query = lambda *a, **k: True
            sc_bot.handle_update({"callback_query": {"id": "cq_reg", "data": "noop", "from": {"first_name": "Sokha", "username": "sokha_kh"}, "message": {"chat": {"id": 999222}, "message_id": 11}}})
            assert "999222" in redis_set and "999222" in redis_hash, (redis_set, redis_hash)

            # 1d) Redis WRONGTYPE error must be recorded & visible (never silently swallowed)
            simulate_wrongtype["active"] = True
            set_store.register_active_chat(777333, first_name="TestErr", sample_text="សួស្តី")
            assert set_store.last_redis_error and "WRONGTYPE" in set_store.last_redis_error
            assert "777333" not in redis_set
            simulate_wrongtype["active"] = False
            set_store.last_redis_error = None

            # 1e) `/addcare` owner guard + manual registration of `820806748` + negative ID guard
            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 888111}, "message_id": 12, "text": "/addcare 820806748"}})
            assert sc_replies and "សម្រាប់តែម្ចាស់" in sc_replies[-1][1], sc_replies

            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 7490981151}, "message_id": 13, "text": "/addcare -100555"}})
            assert sc_replies and "មិនត្រឹមត្រូវ" in sc_replies[-1][1], sc_replies

            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 7490981151}, "message_id": 14, "text": "/addcare 820806748"}})
            assert "820806748" in redis_set and "820806748" in redis_hash, (redis_set, redis_hash)
            assert set_store.is_enabled(820806748) is True
            assert sc_replies and "✅ បានបញ្ចូលគណនី" in sc_replies[-1][1] and "820806748" in sc_replies[-1][1], sc_replies

            # 2) Non-owner cannot run `/sendcare` (and `/sendcare` command MUST NOT flip language to `"en"`)
            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 888111}, "from": {"language_code": "en"}, "message_id": 2, "text": "/sendcare"}})
            assert sc_replies and "សម្រាប់តែម្ចាស់" in sc_replies[-1][1], sc_replies
            assert (set_store.get_record(888111) or {}).get("last_language") == "km"

            # 3) Owner (`7490981151`) runs `/sendcare morning` with user `999222` blocking bot (403) -> delivers to 7490981151, 888111, 820806748 and isolates 999222!
            blocked_cids.add(999222)
            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 7490981151}, "from": {"language_code": "en"}, "message_id": 3, "text": "/sendcare morning"}})
            assert sc_replies and "✅ បានផ្ញើទៅកាន់:" in sc_replies[-1][1], sc_replies
            assert "7490981151" in sc_replies[-1][1] and "888111" in sc_replies[-1][1] and "820806748" in sc_replies[-1][1], sc_replies
            assert "999222" not in sc_replies[-1][1]
            assert set_store.is_enabled(999222) is False
            assert (set_store.get_record(7490981151) or {}).get("last_language") == "km"
            blocked_cids.clear()

            # 3b) Direct command protection + Khmer-first language detection rules
            assert proactive_service.detect_user_language("/start", tg_language_code="en", default=None) is None
            assert proactive_service.detect_user_language("/sendcare", default="km") == "km"
            assert proactive_service.detect_user_language("https://youtu.be/abc123", tg_language_code="en", default=None) is None
            assert proactive_service.detect_user_language("សួស្តី hello", default=None) == "km"
            assert proactive_service.detect_user_language("Hello, how are you today?", default=None) == "en"
            cmd_rec = set_store.register_active_chat(888111, first_name="Dara", last_language="en", sample_text="/myid")
            assert cmd_rec["last_language"] == "km", cmd_rec
            en_rec = set_store.register_active_chat(888111, first_name="Dara", sample_text="Good morning, how are you?")
            assert en_rec["last_language"] == "en", en_rec
            keep_rec = set_store.register_active_chat(888111, first_name="Dara", sample_text="/testcare")
            assert keep_rec["last_language"] == "en", keep_rec
            km_rec = set_store.register_active_chat(888111, first_name="Dara", sample_text="សួស្តី អរគុណច្រើន")
            assert km_rec["last_language"] == "km", km_rec

            # 4) Verify `reset_proactive_slot("morning")` clears today's morning marker so scheduled 7:00 AM fires again
            today_str = proactive_service._get_cambodia_now().strftime("%Y-%m-%d")
            assert set_store.was_slot_sent_today(7490981151, "morning", today_str) is True
            rst = proactive_service.reset_proactive_slot("morning", store=set_store)
            assert rst["ok"] is True and 7490981151 in rst["cleared_chat_ids"], rst
            assert set_store.was_slot_sent_today(7490981151, "morning", today_str) is False

            # 5) Verify `/carestatus` lists active user chat_ids & names + last_ping + non-owner guard
            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 888111}, "message_id": 4, "text": "/carestatus"}})
            assert sc_replies and "សម្រាប់តែម្ចាស់" in sc_replies[-1][1], sc_replies

            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 7490981151}, "message_id": 5, "text": "/carestatus"}})
            assert sc_replies and "មិនទាន់មាន Cron ហៅចូលនៅឡើយទេ" in sc_replies[-1][1], sc_replies
            assert "Asia/Phnom_Penh" in sc_replies[-1][1] and "អ្នកប្រើសកម្មសរុប" in sc_replies[-1][1]
            assert "888111" in sc_replies[-1][1] and "Dara (@dara_study)" in sc_replies[-1][1] and "820806748" in sc_replies[-1][1], sc_replies[-1][1]

            # Record proactive_last_ping into Redis and mark morning sent today
            set_store.record_proactive_ping(slot="morning", status="success", detail="បានផ្ញើ 3 នាក់")
            set_store.mark_slot_sent(7490981151, "morning", today_str)
            assert "proactive_last_ping" in redis_kv
            sc_replies.clear()
            sc_bot.handle_update({"message": {"chat": {"id": 7490981151}, "message_id": 6, "text": "/carestatus"}})
            status_txt = sc_replies[-1][1]
            assert "morning" in status_txt and "success" in status_txt and "ICT" in status_txt, status_txt
            assert "បានផ្ញើរួចហើយ" in status_txt and "មិនទាន់មាន Cron ហៅចូលនៅឡើយទេ" not in status_txt, status_txt
            assert "7490981151" in status_txt and "888111" in status_txt and "820806748" in status_txt, status_txt

        # Verify daily-care.yml uses `?slot=...&key=$CRON_SECRET`
        wf_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".github", "workflows", "daily-care.yml")
        with open(wf_path, "r", encoding="utf-8") as wf_f:
            wf_txt = wf_f.read()
        assert "/api/proactive?slot=" in wf_txt and "&key=${CRON_SECRET}" in wf_txt

        with patch.dict(os.environ, {"CRON_SECRET": ""}, clear=False), \
             patch.object(api_index, "record_proactive_ping", return_value={"ok": True}), \
             patch.object(api_index, "reset_proactive_slot", return_value={"ok": True, "reset_slot": "morning", "cleared_count": 1}) as mock_rst:
            rst_http = _run_http(b"GET /api/proactive?reset_slot=morning HTTP/1.1\r\nHost: localhost\r\n\r\n")
            assert "200 OK" in rst_http and '"reset_slot": "morning"' in rst_http
            mock_rst.assert_called_once_with("morning")

    # 3. Verify Khmer Essay Grades 10-12 (MoEYS outlines, /essay menu, Pro routing, ~3800 chunking)
    assert set(KHMER_ESSAY_STRUCTURES.keys()) == {"explain", "discuss", "compare"}
    assert set(GRADE_LITERATURE_CORPUS.keys()) == {"10", "11", "12"}
    assert "រាមកេរ្តិ៍" in GRADE_LITERATURE_CORPUS["10"]
    assert "ទុំទាវ" in GRADE_LITERATURE_CORPUS["11"]
    assert "ផ្កាស្រពោន" in GRADE_LITERATURE_CORPUS["12"]

    e_info = parse_essay_intent("/essay បែបពិភាក្សាថ្នាក់ទី១១ ទុំទាវ")
    assert e_info and e_info["essay_type"] == "discuss" and e_info["grade"] == "11"
    e_prompt = build_essay_prompt(e_info["topic"], essay_type="discuss", grade="11")
    assert "គម្រោងតែងសេចក្ដីបែបពិភាក្សា" in e_prompt
    assert selectBestModel(e_prompt) == "gemini-2.5-pro"

    # Menu on bare /essay + Multi-chunk long essay delivery (never truncated or rendered as PNG)
    bot_essay = bot_core.TelegramBot(token="test_tok")
    essay_msgs = []
    bot_essay.send_message = lambda cid, txt, **kw: essay_msgs.append((cid, txt, kw.get("reply_markup"))) or True
    bot_essay.handle_update({"message": {"chat": {"id": 12001}, "message_id": 1, "text": "/essay"}})
    assert essay_msgs and "inline_keyboard" in (essay_msgs[-1][2] or {})

    long_essay = "**១. សេចក្ដីផ្ដើម**\n" + ("អក្សរសិល្ប៍ខ្មែរមានតម្លៃអប់រំខ្ពស់ណាស់។\n" * 260)
    assert len(long_essay) > 7600
    assert bot_essay._is_academic_math_or_exercise(long_essay) is False
    # Verify real chunking splits long essay into ~3800 char messages cleanly
    chunks = bot_essay._chunk_message(long_essay, max_chars=3800)
    assert len(chunks) >= 3 and all(len(c) <= 3800 for c in chunks)

    # 4. Verify Health Checker (/health, /health-check PPG Mini App, WHO guidelines)
    resp_hc = _run_http(b"GET /health-check HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert "200 OK" in resp_hc
    assert "public, max-age=3600, stale-while-revalidate=86400" in resp_hc
    assert "getUserMedia" in resp_hc and "torch" in resp_hc and "ppgWave" in resp_hc
    assert 'new TextDecoder("utf-8")' in resp_hc

    bp_high = health_service.evaluate_blood_pressure_who(148, 96)
    assert bp_high["level"] == "high"
    glu_dm = health_service.evaluate_glucose_who(132, fasting=True)
    assert glu_dm["level"] == "high"
    hr_norm = health_service.evaluate_heart_rate_who(74)
    assert hr_norm["level"] == "normal"

    h_prompt = health_service.build_health_analysis_prompt("145/95 ជាតិស្ករ 130 bpm 108", has_photo=False)
    assert "WHO" in h_prompt and selectBestModel(h_prompt) == "gemini-2.5-pro"

    bot_health = bot_core.TelegramBot(token="test_tok")
    health_msgs = []
    bot_health.send_message = lambda cid, txt, **kw: health_msgs.append((cid, txt, kw.get("reply_markup"))) or True
    bot_health.handle_update({"message": {"chat": {"id": 13001}, "message_id": 2, "text": "/health"}})
    assert health_msgs and "/health-check" in json.dumps(health_msgs[-1][2])

    # 5. Verify fresh cold-start still skips new lazy modules (proactive, health, essays)
    cold_script2 = (
        "import sys, api.index, bot_core\n"
        "heavy = [m for m in ('PIL','edge_tts','pytubefix','proactive_service','health_service','prompts.khmer_essay','weather_service','live_service') if m in sys.modules]\n"
        "assert not heavy, f'Loaded heavy on cold start: {heavy}'\n"
        "print('COLD_START_2_OK')\n"
    )
    proc2 = subprocess.run(
        [sys.executable, "-c", cold_script2],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "COLD_START_2_OK" in proc2.stdout

    print("✓ Complete Upgrade Suite passed (Multi-Key, UTF-8, Proactive Cron + /autochat, Essays Gr10-12 + /essay, Health PPG/WHO + /health-check).")


def test_voice_cloning_tts():
    print("Testing Voice Cloning TTS (/setvoice, /voices, /say, /clone, ElevenLabs & Free Zero-Shot Space)...")
    import re
    import tempfile
    import subprocess
    from unittest.mock import MagicMock, patch
    import bot_core
    import voice_clone_service

    # 1. Verify requirements.txt forbids heavy ML libs (torch, torchaudio, TTS, transformers, scipy)
    req_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    with open(req_path, "r", encoding="utf-8") as rf:
        pkg_names = {
            re.split(r'[<>=!~\s]', ln.strip())[0].lower()
            for ln in rf.read().splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
    for banned in ("pandas", "torch", "torchaudio", "tts", "transformers", "scipy", "gradio_client", "huggingface_hub", "imageio-ffmpeg"):
        assert banned not in pkg_names, f"Banned/bloat package '{banned}' found in requirements.txt"
    assert pkg_names == {"requests", "python-dotenv", "pillow", "edge-tts", "pytubefix", "yt-dlp", "openpyxl"}, pkg_names

    # Verify cold-start does not import voice_clone or voice_clone_service
    cold_vc = (
        "import sys, api.index, bot_core\n"
        "assert 'voice_clone' not in sys.modules\n"
        "assert 'voice_clone_service' not in sys.modules\n"
        "print('VC_COLD_OK')\n"
    )
    proc_vc = subprocess.run(
        [sys.executable, "-c", cold_vc],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "VC_COLD_OK" in proc_vc.stdout

    with tempfile.TemporaryDirectory() as tmpdir:
        voice_clone_service.clear_voice_clone_cache()
        vc_store = voice_clone_service.VoiceCloneStore(storage_path=os.path.join(tmpdir, "vc.json"))
        bot = bot_core.TelegramBot(token="test_tok")
        bot.voice_clone_store = vc_store

        sent_msgs = []
        edited_msgs = []
        sent_voices = []
        sent_audios = []
        cb_answers = []

        bot.send_message = lambda chat_id, text, **kw: sent_msgs.append((chat_id, text, kw.get("reply_markup"))) or True
        bot.edit_message_text = lambda chat_id, message_id, text, **kw: edited_msgs.append((chat_id, message_id, text, kw.get("reply_markup"))) or True
        bot.answer_callback_query = lambda cq_id, text="", **kw: cb_answers.append(text) or True
        bot.send_voice = lambda cid, b, **kw: sent_voices.append((cid, b, kw)) or True
        bot.send_audio = lambda cid, b, **kw: sent_audios.append((cid, b, kw)) or True
        bot.get_file_bytes = lambda fid: b"OggS\x00\x02FAKE_SAMPLE_OGG_AUDIO_BYTES_5_TO_20_SEC" + (b"x" * 600)

        # 2a. Flow A: Reply to a voice message with /setvoice សំឡេងខ្ញុំ (no ElevenLabs key -> Free Cloud mode)
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}, clear=False), \
             patch("voice_clone_service.analyze_voice_sample_with_gemini", return_value={"speaker_gender": "male", "ref_text": "Hello Dara"}):
            bot.handle_update({
                "message": {
                    "chat": {"id": 55001},
                    "message_id": 10,
                    "text": "/setvoice សំឡេងខ្ញុំ",
                    "reply_to_message": {
                        "message_id": 9,
                        "voice": {"file_id": "tg_voice_file_1", "mime_type": "audio/ogg", "duration": 8},
                    },
                }
            })
        active = vc_store.get_active_voice(55001)
        assert active is not None
        assert active["voice_name"] == "សំឡេងខ្ញុំ"
        assert active["telegram_file_id"] == "tg_voice_file_1"
        assert active.get("speaker_gender") == "male"
        assert active.get("ref_text") == "Hello Dara"
        assert "សំឡេងខ្ញុំ" in sent_msgs[-1][1]

        # 2b. Flow B: Send `/setvoice Dara Pro` first, then follow up with an audio file
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}, clear=False), \
             patch("voice_clone_service.analyze_voice_sample_with_gemini", return_value={"speaker_gender": "female", "ref_text": "Hi there"}):
            bot.handle_update({
                "message": {"chat": {"id": 55001}, "message_id": 11, "text": "/setvoice Dara Pro"}
            })
            assert "រង់ចាំសំឡេងគំរូ" in sent_msgs[-1][1]
            bot.handle_update({
                "message": {
                    "chat": {"id": 55001},
                    "message_id": 12,
                    "audio": {"file_id": "tg_audio_file_2", "file_name": "dara.mp3", "mime_type": "audio/mpeg", "duration": 12},
                }
            })
        prof = vc_store.get_profile(55001)
        assert len(prof["voices"]) == 2 and prof["active_voice"] == "Dara Pro"

        # 3. Verify /voices menu, callback_data <= 64 bytes, select & delete callbacks
        sent_msgs.clear()
        bot.handle_update({"message": {"chat": {"id": 55001}, "message_id": 13, "text": "/voices"}})
        markup = sent_msgs[-1][2]
        assert markup and len(markup["inline_keyboard"]) == 2
        for row in markup["inline_keyboard"]:
            for btn in row:
                assert len(btn["callback_data"].encode("utf-8")) <= 64

        first_vid = prof["voices"][0]["voice_id"]
        second_vid = prof["voices"][1]["voice_id"]
        bot.handle_update({
            "callback_query": {
                "id": "cq_vc_1",
                "data": f"vc:use:{first_vid}",
                "message": {"chat": {"id": 55001}, "message_id": 13},
            }
        })
        active_used = vc_store.get_active_voice(55001)
        assert active_used is not None
        assert active_used["voice_name"] == "សំឡេងខ្ញុំ"
        bot.handle_update({
            "callback_query": {
                "id": "cq_vc_2",
                "data": f"vc:del:{second_vid}",
                "message": {"chat": {"id": 55001}, "message_id": 13},
            }
        })
        assert len(vc_store.get_profile(55001)["voices"]) == 1

        # 4. Option 1: ElevenLabs Instant Cloning + eleven_multilingual_v2 synthesis on `/say` (sent via sendAudio with duration!)
        el_requests = []

        def _fake_elevenlabs(url, **kwargs):
            el_requests.append((url, kwargs))
            r = MagicMock()
            if "/voices/add" in url:
                r.status_code = 200
                r.json.return_value = {"voice_id": "el_cloned_999"}
                return r
            if "/text-to-speech/el_cloned_999" in url:
                r.status_code = 200
                r.content = b"ID3\x03\x00" + (b"\xaa" * 2500)
                return r
            r.status_code = 404
            r.text = "not found"
            return r

        sent_voices.clear()
        sent_audios.clear()
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "el_secret_key"}, clear=False), \
             patch("requests.post", side_effect=_fake_elevenlabs):
            bot.handle_update({
                "message": {"chat": {"id": 55001}, "message_id": 14, "text": "/say Hello! Welcome to Cambodia."}
            })
        assert len(sent_audios) == 1
        assert sent_audios[0][1].startswith(b"ID3")
        assert sent_audios[0][2]["filename"] == "cloned.mp3"
        assert sent_audios[0][2]["duration"] >= 1
        active_el = vc_store.get_active_voice(55001)
        assert active_el is not None
        assert active_el["elevenlabs_voice_id"] == "el_cloned_999"
        tts_call = [c for c in el_requests if "/text-to-speech/" in c[0]][0]
        assert tts_call[1]["json"]["model_id"] == "eleven_multilingual_v2"

        # Helper to generate valid 2-second WAV > 2KB for duration & >2KB checks
        import io as _io_mod, wave as _wave_mod
        def _make_wav_bytes(seconds=2, rate=8000):
            buf = _io_mod.BytesIO()
            with _wave_mod.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rate)
                wf.writeframes(b"\x01\x00" * (rate * seconds))
            return buf.getvalue()

        valid_wav_2s = _make_wav_bytes(seconds=2)
        assert len(valid_wav_2s) > 2048

        # 5a. Option 2: Free Zero-Shot Gradio Space HTTP fallback for English `/clone`
        vc_store.save_voice(55002, "FreeVoice", "tg_free_fid", mime_type="audio/ogg", filename="ref.ogg", speaker_gender="female")
        gradio_post_calls = []

        def _fake_gradio_post(url, **kwargs):
            gradio_post_calls.append(url)
            r = MagicMock()
            r.status_code = 200
            if url.endswith("/gradio_api/upload"):
                r.json.return_value = ["/tmp/gradio/ref_sample.ogg"]
            else:
                r.json.return_value = {"event_id": "evt_777"}
            return r

        def _fake_gradio_get(url, **kwargs):
            r = MagicMock()
            r.status_code = 200
            if "evt_777" in url:
                r.iter_lines.return_value = [
                    b'event: complete',
                    b'data: [{"url": "https://resembleai-chatterbox.hf.space/gradio_api/file=/tmp/out.wav"}]',
                ]
            else:
                r.content = valid_wav_2s
            return r

        sent_msgs.clear()
        sent_audios.clear()
        sent_voices.clear()
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "https://resembleai-chatterbox.hf.space"}, clear=False), \
             patch("requests.post", side_effect=_fake_gradio_post), \
             patch("requests.get", side_effect=_fake_gradio_get):
            bot.handle_update({
                "message": {"chat": {"id": 55002}, "message_id": 15, "text": "/clone Hello everyone from Cambodia"}
            })
        assert len(sent_audios) == 1 and sent_audios[0][1].startswith(b"RIFF")
        assert sent_audios[0][2]["filename"] == "cloned.wav"
        assert sent_audios[0][2]["duration"] == 2

        # 5b. Strict Khmer 2-Stage Voice Conversion via lightweight pure-`requests` HTTP (zero gradio_client!)
        import voice_service as _vs_mod
        vc_store.save_voice(55003, "MaleVoice", "tg_male_fid", mime_type="audio/ogg", filename="male.oga", speaker_gender="male")
        edge_calls = []
        def _fake_km_edge(txt, **kw):
            edge_calls.append((txt, kw.get("voice")))
            return b"ID3\x03\x00EDGE_KM_GUIDE_" + (b"\x55" * 3000)

        vc_tried = []
        vc_uploads = []
        vc_submits = []
        wait_msgs = []
        deleted_ids = []
        orig_send_with_id = bot.send_message_with_id
        orig_delete_msg = bot.delete_message
        bot.send_message_with_id = lambda cid, txt, **kw: wait_msgs.append((cid, txt)) or 9001
        bot.delete_message = lambda cid, mid: deleted_ids.append((cid, mid)) or True

        def _make_http_vc_mocks(succeed_slug):
            def _post(url, **kw):
                r = MagicMock(status_code=200)
                if "api.telegram.org" in url or "googleapis.com" in url:
                    r.json.return_value = {"ok": True}
                    return r
                if "/upload" in url:
                    f_tuple = kw["files"]["files"]
                    vc_uploads.append((url, f_tuple[0], kw.get("headers")))
                    r.json.return_value = [f"/tmp/gradio/{f_tuple[0]}"]
                    return r
                vc_tried.append(url)
                vc_submits.append((url, kw.get("json"), kw.get("headers")))
                if succeed_slug not in url.lower():
                    r.status_code = 503
                    return r
                r.json.return_value = {"event_id": "evt_vc_ok"}
                return r

            def _get(url, **kw):
                r = MagicMock(status_code=200)
                if "/call/" in url:
                    if "openvoice" in url.lower():
                        arr = ["OK", {"url": "https://myshell-ai-openvoicev2.hf.space/file=/tmp/ov_out.wav"}, {"url": "https://myshell-ai-openvoicev2.hf.space/file=/tmp/ref.wav"}]
                    else:
                        arr = [{"url": "https://plachta-seed-vc.hf.space/file=/tmp/stream_1s.wav"}, {"url": "https://plachta-seed-vc.hf.space/file=/tmp/full_2s.wav"}]
                    r.iter_lines.return_value = [b"event: complete", b"data: " + json.dumps(arr).encode("utf-8")]
                else:
                    r.content = _make_wav_bytes(seconds=1) if "stream_1s" in url else valid_wav_2s
                return r

            return _post, _get

        sent_msgs.clear()
        sent_audios.clear()
        sent_voices.clear()
        vc_post_1, vc_get_1 = _make_http_vc_mocks("plachta-seed-vc")
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "", "REPLICATE_API_TOKEN": "", "HF_TOKEN": "hf_vc_tok"}, clear=False), \
             patch.object(_vs_mod, "text_to_speech", side_effect=_fake_km_edge), \
             patch("requests.post", side_effect=vc_post_1), \
             patch("requests.get", side_effect=vc_get_1):
            bot.handle_update({
                "message": {"chat": {"id": 55003}, "message_id": 150, "text": "/say សួស្តីអ្នកទាំងអស់គ្នា"}
            })
        assert edge_calls and edge_calls[-1][1] == "km-KH-PisethNeural", edge_calls
        assert any("plachta-seed-vc.hf.space/gradio_api/call/predict_1" in u for u in vc_tried), vc_tried
        assert any(fn.endswith(".mp3") for _, fn, _ in vc_uploads) and any(fn.endswith(".ogg") for _, fn, _ in vc_uploads), vc_uploads
        assert vc_submits[0][1]["data"][2:] == [30, 1.0, 0.7, False, True, 0], vc_submits[0]
        assert vc_submits[0][2]["Authorization"] == "Bearer hf_vc_tok"
        # Must send Seed-VC Full Output Audio (2s WAV), NEVER Edge-TTS MP3!
        assert len(sent_audios) == 1 and sent_audios[0][1].startswith(b"RIFF")
        assert sent_audios[0][2]["duration"] == 2
        assert any("កំពុងបម្លែងទៅជាសំឡេង" in w[1] and "MaleVoice" in w[1] for w in wait_msgs), wait_msgs
        assert (55003, 9001) in deleted_ids, deleted_ids

        # Verify strict rule: when ALL Khmer VC servers fail/busy, NEVER send Edge-TTS Piseth/Sreymom fallback!
        sent_audios.clear()
        sent_voices.clear()
        sent_msgs.clear()
        vc_post_fail, vc_get_fail = _make_http_vc_mocks("__none__")
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "", "REPLICATE_API_TOKEN": ""}, clear=False), \
             patch.object(_vs_mod, "text_to_speech", side_effect=_fake_km_edge), \
             patch("requests.post", side_effect=vc_post_fail), \
             patch("requests.get", side_effect=vc_get_fail):
            bot.handle_update({
                "message": {"chat": {"id": 55003}, "message_id": 151, "text": "/say ជម្រាបសួរកម្ពុជា"}
            })
        assert len(sent_audios) == 0 and len(sent_voices) == 0, "MUST NEVER send Piseth/Sreymom audio when VC fails!"
        assert any("Seed-VC" in m[1] and "Queue full" in m[1] for m in sent_msgs), sent_msgs

        bot.send_message_with_id = orig_send_with_id
        bot.delete_message = orig_delete_msg

        # 6. Verify Queue Full / Timeout fallback message encourages retry or ELEVENLABS_API_KEY
        sent_msgs.clear()
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}, clear=False), \
             patch("voice_clone_service.analyze_voice_sample_with_gemini", return_value={"speaker_gender": "female", "ref_text": "Test ref"}), \
             patch("requests.post", side_effect=RuntimeError("Queue full")), \
             patch("requests.get", side_effect=RuntimeError("Queue full")):
            bot.handle_update({
                "message": {"chat": {"id": 55002}, "message_id": 16, "text": "/say Testing busy fallback"}
            })
        assert any("ELEVENLABS_API_KEY" in m[1] and "Queue full" in m[1] for m in sent_msgs), sent_msgs

        # 7. Simulate Vercel Serverless Multi-Container `/setvoice` via Upstash Redis (`pending_setvoice:{chat_id}`, TTL 600s)
        redis_db = {}
        redis_ttls = {}
        redis_ops = []

        def _fake_redis_post(url, **kwargs):
            r = MagicMock(status_code=200)
            payload = kwargs.get("json")
            if isinstance(payload, list) and payload:
                cmd = str(payload[0]).upper()
                redis_ops.append(payload)
                if cmd == "SET" and len(payload) >= 3:
                    k, v = str(payload[1]), str(payload[2])
                    ttl = int(payload[4]) if len(payload) >= 5 and str(payload[3]).upper() == "EX" else None
                    redis_db[k] = v
                    if ttl is not None:
                        redis_ttls[k] = ttl
                    r.json.return_value = {"result": "OK"}
                    return r
                if cmd == "GET" and len(payload) >= 2:
                    r.json.return_value = {"result": redis_db.get(str(payload[1]))}
                    return r
                if cmd == "DEL" and len(payload) >= 2:
                    k = str(payload[1])
                    deleted = 1 if k in redis_db else 0
                    redis_db.pop(k, None)
                    redis_ttls.pop(k, None)
                    r.json.return_value = {"result": deleted}
                    return r
            if "/set/" in url:
                k = url.split("/set/", 1)[1].split("?", 1)[0]
                raw_data = kwargs.get("data", b"")
                val = raw_data.decode("utf-8") if isinstance(raw_data, bytes) else str(raw_data)
                ex_val = (kwargs.get("params") or {}).get("EX")
                redis_db[k] = val
                if ex_val is not None:
                    redis_ttls[k] = int(ex_val)
                redis_ops.append(["POST_SET", k, val, ex_val])
                r.json.return_value = {"result": "OK"}
                return r
            if "/del/" in url:
                k = url.split("/del/", 1)[1].split("?", 1)[0]
                deleted = 1 if k in redis_db else 0
                redis_db.pop(k, None)
                redis_ttls.pop(k, None)
                redis_ops.append(["DEL", k])
                r.json.return_value = {"result": deleted}
                return r
            r.json.return_value = {"result": None}
            return r

        def _fake_redis_get(url, **kwargs):
            r = MagicMock(status_code=200)
            if "/get/" in url:
                k = url.split("/get/", 1)[1].split("?", 1)[0]
                redis_ops.append(["GET", k])
                r.json.return_value = {"result": redis_db.get(k)}
                return r
            r.json.return_value = {"result": None}
            return r

        upstash_env = {
            "UPSTASH_REDIS_REST_URL": "https://mock-upstash.upstash.io",
            "UPSTASH_REDIS_REST_TOKEN": "mock_upstash_tok",
            "ELEVENLABS_API_KEY": "",
        }
        container_a_path = os.path.join(tmpdir, "container_a.json")
        container_b_path = os.path.join(tmpdir, "container_b.json")

        with patch.dict(os.environ, upstash_env, clear=False), \
             patch("voice_clone_service.analyze_voice_sample_with_gemini", return_value={"speaker_gender": "female", "ref_text": "Lina sample"}), \
             patch("requests.post", side_effect=_fake_redis_post), \
             patch("requests.get", side_effect=_fake_redis_get):
            # Request 1 hits Container A: `/setvoice សំឡេងលីណា` (no reply)
            voice_clone_service.clear_voice_clone_cache()
            bot_a = bot_core.TelegramBot(token="tok_a")
            bot_a.voice_clone_store = voice_clone_service.VoiceCloneStore(storage_path=container_a_path)
            a_msgs = []
            bot_a.send_message = lambda cid, txt, **kw: a_msgs.append((cid, txt)) or True
            bot_a.handle_update({
                "message": {"chat": {"id": 77001}, "message_id": 20, "text": "/setvoice សំឡេងលីណា"}
            })
            assert redis_db.get("pending_setvoice:77001") == "សំឡេងលីណា", redis_db
            assert redis_ttls.get("pending_setvoice:77001") == 600, redis_ttls
            assert any("រង់ចាំសំឡេងគំរូ" in m[1] for m in a_msgs)

            # Wipe all Python RAM caches -> Request 2 hits cold Container B (different /tmp file & fresh Bot)
            voice_clone_service.clear_voice_clone_cache()
            bot_b = bot_core.TelegramBot(token="tok_b")
            bot_b.voice_clone_store = voice_clone_service.VoiceCloneStore(storage_path=container_b_path)
            # Pre-seed stale RAM + local profile on Container B to ensure Redis still takes precedence!
            stale_prof = bot_b.voice_clone_store._empty_profile(77001)
            bot_b.voice_clone_store._load_local()["77001"] = stale_prof
            voice_clone_service._VOICE_PROFILE_CACHE[bot_b.voice_clone_store._ttl_key(77001)] = (9e12, stale_prof)

            b_msgs = []
            live_calls = []
            tts_calls = []
            bot_b.send_message = lambda cid, txt, **kw: b_msgs.append((cid, txt)) or True
            bot_b.send_voice = lambda cid, b, **kw: tts_calls.append((cid, b)) or True
            bot_b.get_file_bytes = lambda fid: b"OggS\x00\x02VOICE_SAMPLE" + (b"v" * 200)
            bot_b.solver.solve_voice_live = lambda **kw: live_calls.append(kw) or (True, {
                "speaker_gender": "female", "language": "km", "emotion": "friendly",
                "transcript": "សួស្តី", "reply_text": "សួស្តីចា៎!"
            })

            # Send voice note right after `/setvoice` -> MUST save sample & NEVER call Gemini Voice Chat
            bot_b.handle_update({
                "message": {
                    "chat": {"id": 77001},
                    "message_id": 21,
                    "voice": {"file_id": "tg_sample_lina_1", "mime_type": "audio/ogg", "duration": 9},
                }
            })
            assert len(live_calls) == 0, f"Gemini Voice Chat must NOT run when pending_setvoice exists! {live_calls}"
            assert "pending_setvoice:77001" not in redis_db, "pending_setvoice:{chat_id} must be deleted after capture"
            assert any("បានរក្សាទុកសំឡេងគំរូ" in m[1] and "សំឡេងលីណា" in m[1] for m in b_msgs), b_msgs
            b_active = bot_b.voice_clone_store.get_active_voice(77001)
            assert b_active is not None and b_active["voice_name"] == "សំឡេងលីណា"
            assert b_active["telegram_file_id"] == "tg_sample_lina_1"

            # Next normal voice message (no pending key left) -> MUST route to Gemini Voice Chat normally
            with patch.object(bot_core, "text_to_speech", return_value=b"NORMAL_CHAT_TTS"):
                bot_b.handle_update({
                    "message": {
                        "chat": {"id": 77001},
                        "message_id": 22,
                        "voice": {"file_id": "tg_normal_chat_2", "mime_type": "audio/ogg", "duration": 4},
                    }
                })
            assert len(live_calls) == 1, "Subsequent normal voice note should route to Gemini Voice Chat"
            assert len(tts_calls) == 1

            # Verify Reply-to-audio clears any old pending_setvoice key
            bot_b.handle_update({
                "message": {"chat": {"id": 77001}, "message_id": 23, "text": "/setvoice OldPending"}
            })
            assert redis_db.get("pending_setvoice:77001") == "OldPending"
            bot_b.handle_update({
                "message": {
                    "chat": {"id": 77001},
                    "message_id": 24,
                    "text": "/setvoice QuickAudio",
                    "reply_to_message": {
                        "message_id": 23,
                        "audio": {"file_id": "tg_quick_audio", "file_name": "q.mp3", "mime_type": "audio/mpeg", "duration": 7},
                    },
                }
            })
            assert "pending_setvoice:77001" not in redis_db
            q_active = bot_b.voice_clone_store.get_active_voice(77001)
            assert q_active is not None and q_active["voice_name"] == "QuickAudio"

            # Verify truly cold lazy TelegramBot (`_voice_clone_store is None`) triggers `pending_setvoice` via env
            redis_db["pending_setvoice:77003"] = "សំឡេងត្រជាក់"
            bot_lazy = bot_core.TelegramBot(token="tok_lazy")
            assert bot_lazy._voice_clone_store is None
            lazy_msgs = []
            lazy_live = []
            bot_lazy.send_message = lambda cid, txt, **kw: lazy_msgs.append((cid, txt)) or True
            bot_lazy.get_file_bytes = lambda fid: b"OggS\x00\x02COLD_SAMPLE" + (b"c" * 200)
            bot_lazy.solver.solve_voice_live = lambda **kw: lazy_live.append(kw) or (True, {"reply_text": "nope"})
            try:
                bot_lazy.handle_update({
                    "message": {
                        "chat": {"id": 77003},
                        "message_id": 25,
                        "audio": {"file_id": "tg_cold_audio_3", "file_name": "cold.mp3", "mime_type": "audio/mpeg", "duration": 6},
                    }
                })
                assert len(lazy_live) == 0
                assert "pending_setvoice:77003" not in redis_db
                assert any("សំឡេងត្រជាក់" in m[1] for m in lazy_msgs), lazy_msgs
            finally:
                default_vc_file = os.path.join(os.path.dirname(os.path.abspath(bot_core.__file__)), "voice_clones.json")
                if os.path.exists(default_vc_file):
                    try:
                        os.remove(default_vc_file)
                    except Exception:
                        pass

        # 8. Verify 10-minute (600s) local TTL expiry prevents stale capture
        voice_clone_service.clear_voice_clone_cache()
        ttl_store = voice_clone_service.VoiceCloneStore(storage_path=os.path.join(tmpdir, "ttl.json"))
        ttl_store.set_pending_voice(77002, "ExpiredVoice", ttl_sec=-5)
        assert ttl_store.pop_pending_voice(77002) is None

        # 9. Verify pure-`requests` HTTP + `.oga` -> `.ogg` + HF_TOKEN + Chatterbox #1 + Gemini F5 ref_text (zero gradio_client!)
        assert voice_clone_service.DEFAULT_FREE_CLONE_SPACES == [
            "ResembleAI/Chatterbox",
            "SWivid/F5-TTS",
            "tonyassi/voice-clone",
            "mrfakename/E2-F5-TTS",
        ]
        for mod_file in ("voice_clone.py", "voice_clone_service.py", "bot_core.py"):
            src_txt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), mod_file), encoding="utf-8").read()
            assert "import gradio_client" not in src_txt, f"gradio_client import must not exist in {mod_file}"

        vc_store.save_voice(55009, "OgaSampleVoice", "tg_oga_fid", mime_type="audio/ogg", filename="voice_note.oga")
        tried_spaces = []
        uploaded_names = []
        auth_headers = []
        submit_payloads = []

        def _make_http_tts_mocks(succeed_slug):
            def _post(url, **kw):
                r = MagicMock(status_code=200)
                if "api.telegram.org" in url or "googleapis.com" in url:
                    r.json.return_value = {"ok": True}
                    return r
                if "/upload" in url:
                    fn = kw["files"]["files"][0]
                    uploaded_names.append(fn)
                    auth_headers.append((kw.get("headers") or {}).get("Authorization"))
                    if succeed_slug not in url.lower():
                        r.status_code = 503
                        return r
                    r.json.return_value = [f"/tmp/gradio/{fn}"]
                    return r
                tried_spaces.append(url)
                submit_payloads.append((url, kw.get("json"), kw.get("headers")))
                if succeed_slug not in url.lower():
                    r.status_code = 503
                    return r
                r.json.return_value = {"event_id": "evt_tts_1"}
                return r

            def _get(url, **kw):
                r = MagicMock(status_code=200)
                if "/call/" in url:
                    r.iter_lines.return_value = [
                        b"event: complete",
                        b'data: [{"url": "https://space.hf.space/file=/tmp/out.wav"}]',
                    ]
                else:
                    r.content = valid_wav_2s
                return r

            return _post, _get

        # 9a. Priority #1: ResembleAI/Chatterbox succeeds directly via HTTP with HF_TOKEN & exact duration
        sent_audios.clear()
        sent_voices.clear()
        sent_msgs.clear()
        p_cb, g_cb = _make_http_tts_mocks("resembleai-chatterbox")
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "", "HF_TOKEN": "hf_test_tok_999"}, clear=False), \
             patch("requests.post", side_effect=p_cb), \
             patch("requests.get", side_effect=g_cb):
            bot.handle_update({
                "message": {"chat": {"id": 55009}, "message_id": 30, "text": "/say I want to go to school"}
            })

        assert any("resembleai-chatterbox.hf.space/gradio_api/call/generate_tts_audio" in u for u in tried_spaces), tried_spaces
        assert all(fn.endswith(".ogg") and not fn.endswith(".oga") for fn in uploaded_names), uploaded_names
        assert all(h == "Bearer hf_test_tok_999" for h in auth_headers), auth_headers
        assert submit_payloads[0][1]["data"][0] == "I want to go to school"
        assert len(sent_audios) == 1 and sent_audios[0][1].startswith(b"RIFF")
        assert sent_audios[0][2]["duration"] == 2

        # 9b. When Chatterbox is busy, fallback to SWivid/F5-TTS MUST transcribe non-empty `ref_text` via gemini-2.5-flash!
        tried_spaces.clear()
        submit_payloads.clear()
        sent_audios.clear()
        p_f5, g_f5 = _make_http_tts_mocks("swivid-f5-tts")
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "", "HF_TOKEN": "hf_test_tok_999"}, clear=False), \
             patch("voice_clone_service.analyze_voice_sample_with_gemini", return_value={"speaker_gender": "male", "ref_text": "My transcribed sample"}), \
             patch("requests.post", side_effect=p_f5), \
             patch("requests.get", side_effect=g_f5):
            bot.handle_update({
                "message": {"chat": {"id": 55009}, "message_id": 31, "text": "/say Hello F5 TTS!"}
            })
        assert any("swivid-f5-tts.hf.space/gradio_api/call/predict" in u for u in tried_spaces), tried_spaces
        assert submit_payloads[0][1]["data"][1] == "My transcribed sample"
        assert submit_payloads[0][1]["data"][2] == "Hello F5 TTS!"
        assert len(sent_audios) == 1 and sent_audios[0][2]["duration"] == 2

        # 9c. Fallback to Space #3 (`tonyassi/voice-clone`) + >2KB tiny-file rejection
        tried_spaces.clear()
        submit_payloads.clear()
        sent_audios.clear()
        p_ta, g_ta = _make_http_tts_mocks("tonyassi-voice-clone")
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": "", "HF_TOKEN": "hf_test_tok_999"}, clear=False), \
             patch("requests.post", side_effect=p_ta), \
             patch("requests.get", side_effect=g_ta):
            bot.handle_update({
                "message": {"chat": {"id": 55009}, "message_id": 32, "text": "/say Fallback to Tonyassi"}
            })
        assert any("tonyassi-voice-clone.hf.space/gradio_api/call/clone" in u for u in tried_spaces), tried_spaces
        assert len(sent_audios) == 1

        tiny_bad = os.path.join(tmpdir, "tiny.wav")
        with open(tiny_bad, "wb") as twf:
            twf.write(b"RIFF\x24\x00\x00\x00WAVE" + (b"\x00" * 100))
        read_tiny, _ = voice_clone_service._read_gradio_result_bytes(tiny_bad)
        assert read_tiny is None, "Files <= 2KB must be rejected so 00:00 silent clips trigger fallback"

        # 10. Verify real Gemini 2.5 Flash audio analyzer payload & JSON parsing + WAV duration calculation
        gem_posts = []
        def _fake_gem_audio(url, **kw):
            gem_posts.append((url, kw))
            r = MagicMock(status_code=200)
            r.json.return_value = {"candidates": [{"content": {"parts": [{"text": '{"speaker_gender":"male","ref_text":"Hello world from sample"}'}]}}]}
            return r

        with patch.dict(os.environ, {"GEMINI_API_KEY": "gem_test_key"}, clear=False), \
             patch("requests.post", side_effect=_fake_gem_audio):
            analyzed = voice_clone_service.analyze_voice_sample_with_gemini(valid_wav_2s, filename="clip.wav", mime_type="audio/wav")
        assert analyzed == {"speaker_gender": "male", "ref_text": "Hello world from sample"}, analyzed
        assert "gemini-2.5-flash" in gem_posts[0][0]
        assert gem_posts[0][1]["json"]["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 0
        assert voice_clone_service.extract_audio_duration_seconds(valid_wav_2s) == 2

        # 11. Verify Replicate API VC fast-lane, OpenVoiceV2 VC fallback, vercel.json Hobby config, and open access for ALL users
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vercel.json"), "r", encoding="utf-8") as vjf:
            vj_vc = json.load(vjf)
        assert vj_vc["regions"] == ["sin1"]
        assert "crons" not in vj_vc
        assert "functions" not in vj_vc

        rep_posts = []
        def _fake_rep_post(url, **kw):
            rep_posts.append((url, kw))
            r = MagicMock(status_code=201)
            r.json.return_value = {"status": "succeeded", "output": "https://replicate.delivery/mock/vc_out.wav"}
            return r
        def _fake_rep_get(url, **kw):
            r = MagicMock(status_code=200)
            r.content = valid_wav_2s
            return r

        sent_audios.clear()
        with patch.dict(os.environ, {"REPLICATE_API_TOKEN": "r8_mock_token", "ELEVENLABS_API_KEY": ""}, clear=False), \
             patch.object(_vs_mod, "text_to_speech", side_effect=_fake_km_edge), \
             patch("requests.post", side_effect=_fake_rep_post), \
             patch("requests.get", side_effect=_fake_rep_get):
            bot.handle_update({
                "message": {"chat": {"id": 55003}, "message_id": 152, "text": "/say តេស្ត Replicate"}
            })
        rep_calls = [p for p in rep_posts if "api.replicate.com" in p[0]]
        assert rep_calls, rep_posts
        assert "source_audio" in rep_calls[0][1]["json"]["input"] and "reference_audio" in rep_calls[0][1]["json"]["input"]
        assert len(sent_audios) == 1 and sent_audios[0][1].startswith(b"RIFF")

        # OpenVoiceV2 HTTP fallback when Seed-VC fails
        vc_tried.clear()
        sent_audios.clear()
        vc_post_ov, vc_get_ov = _make_http_vc_mocks("myshell-ai-openvoicev2")
        with patch.dict(os.environ, {"REPLICATE_API_TOKEN": "", "ELEVENLABS_API_KEY": "", "VOICE_CLONE_SPACE_URL": ""}, clear=False), \
             patch.object(_vs_mod, "text_to_speech", side_effect=_fake_km_edge), \
             patch("requests.post", side_effect=vc_post_ov), \
             patch("requests.get", side_effect=vc_get_ov):
            bot.handle_update({
                "message": {"chat": {"id": 55003}, "message_id": 153, "text": "/say តេស្ត OpenVoiceV2"}
            })
        assert any("myshell-ai-openvoicev2.hf.space/gradio_api/call/predict" in u for u in vc_tried), vc_tried
        assert len(sent_audios) == 1 and sent_audios[0][2]["duration"] == 2

        # Verify ANY non-owner user (even when OWNER_CHAT_ID is set) can use /start and regular chat freely!
        sent_msgs.clear()
        bot.solver.solve = lambda **kw: (True, "ឆ្លើយតបទៅអ្នកប្រើគ្រប់គ្នា ❤️")
        with patch.dict(os.environ, {"OWNER_CHAT_ID": "999999999"}, clear=False):
            bot.handle_update({"message": {"chat": {"id": 123123123}, "message_id": 201, "text": "/start@SomeBot"}})
            bot.handle_update({"message": {"chat": {"id": 456456456}, "message_id": 202, "text": "សួស្តី"}})
        assert any(m[0] == 123123123 and "សួស្តី" in m[1] for m in sent_msgs), sent_msgs
        assert any(m[0] == 456456456 and "អ្នកប្រើគ្រប់គ្នា" in m[1] for m in sent_msgs), sent_msgs

        # 12. Verify isolated `voice_clone.py` try...except fault-isolation & pure-requests Vercel fallback (no gradio_client)
        import voice_clone as _vc_isolated
        assert os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_clone.py"))

        # Even if `voice_clone.try_handle_incoming_voice_sample` throws, normal voice chat MUST still run!
        sent_voices.clear()
        bot.solver.solve_voice_live = lambda **kw: (True, {
            "reply_text": "សួស្តីបង ❤️",
            "speaker_gender": "male",
            "language": "km",
            "emotion": "warm",
            "transcript": "សួស្តី",
        })
        with patch.object(_vc_isolated, "try_handle_incoming_voice_sample", side_effect=RuntimeError("simulated vc crash")), \
             patch.dict(bot_core.__dict__, {"text_to_speech": lambda *a, **kw: b"EDGE_REPLY_MP3"}):
            bot.handle_update({
                "message": {
                    "chat": {"id": 88999},
                    "message_id": 199,
                    "voice": {"file_id": "normal_voice_fid", "duration": 3},
                }
            })
        assert len(sent_voices) == 1 and sent_voices[0][1] == b"EDGE_REPLY_MP3", sent_voices

        # Pure-requests VC fallback when `gradio_client` is NOT installed on Vercel
        def _fake_pure_post(url, **kw):
            r = MagicMock(status_code=200)
            if "/upload" in url:
                r.json.return_value = ["/tmp/gradio/uploaded.ogg"]
            else:
                r.json.return_value = {"event_id": "evt_vc_1"}
            return r

        def _fake_pure_get(url, **kw):
            r = MagicMock(status_code=200)
            if "/call/" in url:
                sse_line = json.dumps([
                    {"url": "https://plachta-seed-vc.hf.space/file=/tmp/stream.wav"},
                    {"url": "https://plachta-seed-vc.hf.space/file=/tmp/full.wav"},
                ]).encode("utf-8")
                r.iter_lines.return_value = [b"event: complete", b"data: " + sse_line]
            else:
                r.content = valid_wav_2s
            return r

        with patch.dict(sys.modules, {"gradio_client": None}), \
             patch("requests.post", side_effect=_fake_pure_post), \
             patch("requests.get", side_effect=_fake_pure_get):
            vc_bytes, vc_err = voice_clone_service._call_voice_conversion_space(
                "Plachta/Seed-VC",
                b"ID3\x03\x00FAKE_KH_MP3" + (b"\x55" * 3000),
                b"OggS" + (b"\x11" * 3000),
                text="សួស្តី",
            )
        assert vc_err == "" and vc_bytes == valid_wav_2s

    print("✓ Voice Cloning TTS (isolated voice_clone.py, Vercel <250MB pure-requests, Seed-VC/OpenVoiceV2/Replicate & fault isolation) passed.")


def test_excel_automation_engine():
    print("Testing Smart Excel Auto-Fill Engine (openpyxl, Deep Inspector, Safe Merged/Formula Writer, Photo/Voice/Text)...")
    import io
    import json
    import tempfile
    from unittest.mock import MagicMock, patch
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Border, Font, Side
    import excel_engine
    from bot_core import TelegramBot

    # 1. Verify requirements.txt includes openpyxl and NO heavy pandas
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt"), "r", encoding="utf-8") as rf:
        reqs_txt = rf.read().lower()
    assert "openpyxl" in reqs_txt and "pandas" not in reqs_txt, reqs_txt

    # 2. Build a realistic formatted `.xlsx` workbook with Merged Cells, Khmer OS fonts, Borders, Alignment, & Formulas
    wb = Workbook()
    ws = wb.active
    ws.title = "ពិន្ទុ"
    thin = Side(style="thin", color="000000")
    brd = Border(left=thin, right=thin, top=thin, bottom=thin)
    kh_font = Font(name="Khmer OS Battambang", size=11, color="1F4E78")
    center_align = Alignment(horizontal="center", vertical="center")

    ws.merge_cells("A1:F1")
    ws["A1"] = "តារាងពិន្ទុសិស្សប្រចាំខែ"
    ws["A1"].font = Font(name="Khmer OS Moul Light", size=13, bold=True)
    ws["A1"].alignment = center_align

    ws.merge_cells("B2:C2")
    ws["B2"] = "ព័ត៌មានសិស្ស"
    ws.column_dimensions["B"].width = 24.5

    headers = ["ល.រ", "ឈ្មោះ", "គណិត", "រូប", "គីមី", "សរុប"]
    for idx, h in enumerate(headers, start=1):
        c = ws.cell(row=3, column=idx, value=h)
        c.font = kh_font
        c.border = brd
        c.alignment = center_align

    # Row 4 (filled template row with formula)
    row4_vals = [1, "សុខា", 80, 75, 90, "=SUM(C4:E4)"]
    for idx, v in enumerate(row4_vals, start=1):
        c = ws.cell(row=4, column=idx, value=v)
        c.font = kh_font
        c.border = brd
        c.alignment = center_align

    # Row 5 (partially empty scores + formula)
    row5_vals = [2, "ដារ៉ា", None, None, None, "=SUM(C5:E5)"]
    for idx, v in enumerate(row5_vals, start=1):
        c = ws.cell(row=5, column=idx, value=v)
        c.font = kh_font
        c.border = brd
        c.alignment = center_align

    ws2 = wb.create_sheet(title="សង្ខេប")
    ws2["A1"] = "ចំនួនសរុប"

    tmpl_buf = io.BytesIO()
    wb.save(tmpl_buf)
    tmpl_bytes = tmpl_buf.getvalue()

    # 3. Verify Deep Sheet Inspector
    insp = excel_engine.inspect_workbook(tmpl_bytes)
    assert insp["sheetnames"] == ["ពិន្ទុ", "សង្ខេប"]
    sh1 = insp["sheets"][0]
    assert "A1:F1" in sh1["merged_ranges"] and "B2:C2" in sh1["merged_ranges"]
    f_cells = [fc["cell"] for fc in sh1["formula_cells"]]
    assert "F4" in f_cells and "F5" in f_cells
    schema_txt = excel_engine.format_schema_for_prompt(insp)
    assert "Merged Ranges" in schema_txt and "F4=[FORMULA:=SUM(C4:E4)]" in schema_txt

    # 4. Verify Safe Workbook Writer:
    #    - Writing to merged sub-cell "D1" & "C2" redirects to top-left ("A1", "B2") without MergedCell error
    #    - Trying to overwrite protected formula "F4" with 999 is blocked
    #    - Adding new row 6 clones Khmer OS Battambang font, border, alignment, AND translates formula =SUM(C6:E6)
    #    - Direct update on row 7 auto-clones template styling & formula =SUM(C7:E7)
    plan = {
        "is_excel_task": True,
        "summary_kh": "បានបំពេញពិន្ទុដារ៉ា និងបន្ថែមសិស្សថ្មី ២ នាក់",
        "output_filename": "scores_updated.xlsx",
        "allow_formula_overwrite": False,
        "new_rows": [
            {"sheet": "ពិន្ទុ", "template_row": 4, "target_row": 6, "values": {"A": "3", "B": "នីសា", "C": "88", "D": 92, "E": 85}},
        ],
        "updates": [
            {"sheet": "ពិន្ទុ", "cell": "D1", "value": "តារាងពិន្ទុខែធ្នូ"},
            {"sheet": "ពិន្ទុ", "cell": "C2", "value": "សិស្សឆ្នើម"},
            {"sheet": "ពិន្ទុ", "cell": "C5", "value": "95"},
            {"sheet": "ពិន្ទុ", "cell": "D5", "value": 85},
            {"sheet": "ពិន្ទុ", "cell": "E5", "value": 90},
            {"sheet": "ពិន្ទុ", "cell": "F4", "value": 999},  # MUST be ignored to protect formula!
            {"sheet": "ពិន្ទុ", "cell": "A7", "value": "004"},
            {"sheet": "ពិន្ទុ", "cell": "B7", "value": "វណ្ណា"},
            {"sheet": "ពិន្ទុ", "cell": "C7", "value": 70},
        ],
    }
    out_bytes, out_name, sum_kh = excel_engine.apply_excel_plan_safely(tmpl_bytes, plan)
    assert out_name == "scores_updated.xlsx" and "បានការពាររូបមន្តដើម" in sum_kh

    wb_out = load_workbook(io.BytesIO(out_bytes), data_only=False)
    ws_out = wb_out["ពិន្ទុ"]
    assert ws_out["A1"].value == "តារាងពិន្ទុខែធ្នូ"
    assert ws_out["B2"].value == "សិស្សឆ្នើម"
    assert ws_out["C5"].value == 95 and isinstance(ws_out["C5"].value, int)
    assert ws_out["F4"].value == "=SUM(C4:E4)", f"Formula F4 overwritten! {ws_out['F4'].value}"
    assert ws_out["B6"].value == "នីសា" and ws_out["C6"].value == 88
    assert ws_out["F6"].value == "=SUM(C6:E6)"
    assert ws_out["A7"].value == "004"  # Leading-zero ID preserved as str
    assert ws_out["F7"].value == "=SUM(C7:E7)"
    assert ws_out["B6"].font.name == "Khmer OS Battambang"
    assert ws_out["B6"].border.bottom.style == "thin"
    assert ws_out["B6"].alignment.horizontal == "center"
    assert ws_out.column_dimensions["B"].width == 24.5

    # 5. Verify Create New Excel Workbook from scratch
    scratch_plan = {
        "is_excel_task": True,
        "summary_kh": "បានបង្កើតតារាងចំណាយថ្មី",
        "output_filename": "expenses.xlsx",
        "sheets": [{
            "name": "ចំណាយ",
            "title": "បញ្ជីចំណាយប្រចាំថ្ងៃ",
            "headers": ["ល.រ", "មុខទំនិញ", "តម្លៃ"],
            "rows": [[1, "ប៊ិច", 2000], [2, "សៀវភៅ", 5000]],
            "formulas": [{"cell": "C5", "formula": "=SUM(C3:C4)"}],
        }],
    }
    scr_bytes, scr_name, _ = excel_engine.create_new_excel_workbook(scratch_plan)
    wb_scr = load_workbook(io.BytesIO(scr_bytes), data_only=False)
    ws_scr = wb_scr["ចំណាយ"]
    assert scr_name == "expenses.xlsx" and ws_scr["A1"].value == "បញ្ជីចំណាយប្រចាំថ្ងៃ"
    assert ws_scr["C5"].value == "=SUM(C3:C4)" and ws_scr["B3"].border.top.style == "thin"

    # 6. Verify all 3 TelegramBot flows (Upload `.xlsx`, Reply to `.xlsx`, & Cold-start KV Smart State + Photo/Voice/Text)
    with tempfile.TemporaryDirectory() as tmp:
        state_file = os.path.join(tmp, "excel_states.json")
        bot = TelegramBot(token="fake_token")
        bot.excel_state_store = excel_engine.ExcelFileStateStore(storage_path=state_file)

        sent_msgs = []
        sent_docs = []
        bot.send_chat_action = lambda cid, act="typing": None
        bot.send_message = lambda cid, txt, **kw: sent_msgs.append((cid, txt, kw))
        bot.send_document = lambda **kw: (sent_docs.append(kw) or f"NEW_XLSX_FID_{len(sent_docs)}")

        tg_files = {"UP_XLSX_1": tmpl_bytes, "PHOTO_LIST_1": b"\xff\xd8\xffFAKE_JPEG", "VOICE_1": b"OggS_FAKE"}
        bot.get_file_bytes = lambda fid: tg_files.get(fid)

        # Flow A: Upload `.xlsx` without caption -> saves Smart State & replies with schema summary
        bot.handle_update({
            "message": {
                "chat": {"id": 4444},
                "message_id": 10,
                "document": {
                    "file_id": "UP_XLSX_1",
                    "file_name": "class_scores.xlsx",
                    "mime_type": excel_engine.EXCEL_MIME_TYPE,
                    "file_size": len(tmpl_bytes),
                },
            }
        })
        assert len(sent_msgs) == 1 and "class_scores.xlsx" in sent_msgs[0][1]
        saved_st = bot.excel_state_store.get_state(4444)
        assert saved_st and saved_st["telegram_file_id"] == "UP_XLSX_1"

        # Flow B: Reply with a Photo to an `.xlsx` document -> Gemini Vision maps table & sendDocument returns updated `.xlsx`
        gemini_calls = []

        def _fake_excel_gemini(url, **kw):
            gemini_calls.append((url, kw.get("json")))
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                "is_excel_task": True,
                                "summary_kh": "បានអានរូបថត និងបំពេញពិន្ទុដារ៉ា",
                                "output_filename": "class_scores_filled.xlsx",
                                "updates": [
                                    {"sheet": "ពិន្ទុ", "cell": "C5", "value": 82},
                                    {"sheet": "ពិន្ទុ", "cell": "D5", "value": 88},
                                    {"sheet": "ពិន្ទុ", "cell": "E5", "value": 91},
                                ],
                            }, ensure_ascii=False)
                        }]
                    }
                }]
            }
            return r

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_excel_gemini):
            bot.handle_update({
                "message": {
                    "chat": {"id": 4444},
                    "message_id": 11,
                    "caption": "បំពេញពិន្ទុដារ៉ាពីរូបនេះ",
                    "photo": [{"file_id": "PHOTO_LIST_1", "width": 800, "height": 600}],
                    "reply_to_message": {
                        "message_id": 10,
                        "document": {
                            "file_id": "UP_XLSX_1",
                            "file_name": "class_scores.xlsx",
                            "mime_type": excel_engine.EXCEL_MIME_TYPE,
                        },
                    },
                }
            })

        assert len(gemini_calls) == 1
        assert "gemini-2.5-flash" in gemini_calls[0][0]
        assert gemini_calls[0][1]["generationConfig"]["responseMimeType"] == "application/json"
        parts_sent = gemini_calls[0][1]["contents"][0]["parts"]
        assert parts_sent[0]["inline_data"]["mime_type"] == "image/jpeg"
        assert len(sent_docs) == 1 and sent_docs[0]["filename"] == "class_scores_filled.xlsx"
        wb_b = load_workbook(io.BytesIO(sent_docs[0]["file_bytes"]), data_only=False)
        assert wb_b["ពិន្ទុ"]["C5"].value == 82 and wb_b["ពិន្ទុ"]["F5"].value == "=SUM(C5:E5)"
        assert bot.excel_state_store.get_state(4444)["telegram_file_id"] == "NEW_XLSX_FID_1"

        # Flow C: Cold-start new Vercel Bot instance fetches saved state from KV & processes follow-up Voice message
        tg_files["NEW_XLSX_FID_1"] = sent_docs[0]["file_bytes"]
        kv_state_json = json.dumps({
            "telegram_file_id": "NEW_XLSX_FID_1",
            "file_name": "class_scores_filled.xlsx",
            "sheet_schema": insp,
            "updated_at": "2026-12-06 11:05:00",
        }, ensure_ascii=False)

        cold_bot = TelegramBot(token="fake_token")
        cold_docs = []
        cold_msgs = []
        cold_bot.send_chat_action = lambda cid, act="typing": None
        cold_bot.send_message = lambda cid, txt, **kw: cold_msgs.append((cid, txt))
        cold_bot.send_document = lambda **kw: (cold_docs.append(kw) or "NEW_XLSX_FID_2")
        cold_bot.get_file_bytes = lambda fid: tg_files.get(fid)

        def _fake_kv_get(url, **kw):
            r = MagicMock(status_code=200)
            if "excel_state:4444" in url:
                r.json.return_value = {"result": kv_state_json}
            else:
                r.json.return_value = {"result": None}
            return r

        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "fake_gem_key",
            "KV_REST_API_URL": "https://fake-kv.upstash.io",
            "KV_REST_API_TOKEN": "fake_tok",
        }, clear=False), \
             patch("excel_engine.requests.get", side_effect=_fake_kv_get), \
             patch("excel_engine.requests.post", return_value=MagicMock(status_code=200)), \
             patch("excel_engine.http_post", side_effect=_fake_excel_gemini):
            cold_bot.excel_state_store = excel_engine.ExcelFileStateStore(
                storage_path=os.path.join(tmp, "cold_empty.json")
            )
            cold_bot.handle_update({
                "message": {
                    "chat": {"id": 4444},
                    "message_id": 12,
                    "voice": {"file_id": "VOICE_1", "duration": 4},
                }
            })
        assert len(cold_docs) == 1
        assert len(gemini_calls) == 2 and gemini_calls[1][1]["contents"][0]["parts"][0]["inline_data"]["mime_type"] == "audio/ogg"

        # /excelclear removes session cleanly
        cold_bot.handle_update({"message": {"chat": {"id": 4444}, "message_id": 13, "text": "/excelclear"}})
        assert cold_bot.excel_state_store.get_state(4444) is None

        # Flow D: 120-row student list -> full-row inspection + QA counting (`answer_question`) + pre-asked question on captionless upload
        big_wb = Workbook()
        bws = big_wb.active
        bws.title = "សិស្ស"
        bws.append(["ល.រ", "ឈ្មោះ", "ភេទ"])
        for i in range(1, 121):
            bws.append([i, f"សិស្ស_{i}", "ស្រី" if i <= 65 else "ប្រុស"])
        big_buf = io.BytesIO()
        big_wb.save(big_buf)
        big_bytes = big_buf.getvalue()

        big_insp = excel_engine.inspect_workbook(big_bytes)
        assert big_insp["total_data_rows"] == 121
        big_prompt = excel_engine.format_schema_for_prompt(big_insp)
        assert "Row 121:" in big_prompt and "សិស្ស_120" in big_prompt

        tg_files["BIG_XLSX"] = big_bytes
        tg_files["OLD_XLS"] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1FAKE_LEGACY_XLS"
        qa_bot = TelegramBot(token="fake_token")
        qa_bot.excel_state_store = excel_engine.ExcelFileStateStore(storage_path=os.path.join(tmp, "qa_states.json"))
        qa_bot.solver.memory.storage_path = os.path.join(tmp, "qa_chat_hist.json")
        qa_bot.solver.memory._cache.clear()
        qa_msgs = []
        qa_docs = []
        qa_bot.send_chat_action = lambda cid, act="typing": None
        qa_bot.send_message = lambda cid, txt, **kw: qa_msgs.append((cid, txt, kw))
        qa_bot.send_document = lambda **kw: (qa_docs.append(kw) or "BIG_DOC_SENT")
        qa_bot.get_file_bytes = lambda fid: tg_files.get(fid)

        # Simulate user asked a question right BEFORE forwarding the caption-less `.xlsx`
        qa_bot.solver.memory.append_in_memory(
            7777,
            "ពិនិត្យមើលតើមានសិស្សក្នុងហ្នឹងប៉ុន្មាននាក់ ស្រីប៉ុន្មាន?",
            "សូមផ្ញើឯកសារ Excel មកឱ្យខ្ញុំពិនិត្យមើល។",
        )

        def _fake_qa_gemini(url, **kw):
            r = MagicMock(status_code=200)
            r.json.return_value = {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                "is_excel_task": True,
                                "action": "answer_question",
                                "answer_kh": "មានសិស្សសរុប ១២០ នាក់ ក្នុងនោះសិស្សស្រី ៦៥ នាក់ និងប្រុស ៥៥ នាក់។",
                            }, ensure_ascii=False)
                        }]
                    }
                }]
            }
            return r

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_qa_gemini):
            qa_bot.handle_update({
                "message": {
                    "chat": {"id": 7777},
                    "message_id": 20,
                    "document": {
                        "file_id": "BIG_XLSX",
                        "file_name": "students_120.xlsx",
                        "mime_type": excel_engine.EXCEL_MIME_TYPE,
                        "file_size": len(big_bytes),
                    },
                }
            })
        assert len(qa_docs) == 0, "QA question MUST reply with text, NOT re-send unchanged xlsx!"
        assert len(qa_msgs) == 1 and "students_120.xlsx" in qa_msgs[0][1] and "១២០ នាក់" in qa_msgs[0][1], qa_msgs

        # Follow-up short query "ស្រីប៉ុន្មាននាក់?" using Priority 3 (`last_excel_file_id`)
        qa_msgs.clear()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_qa_gemini):
            qa_bot.handle_update({"message": {"chat": {"id": 7777}, "message_id": 21, "text": "ស្រីប៉ុន្មាននាក់?"}})
        assert len(qa_msgs) == 1 and "៦៥ នាក់" in qa_msgs[0][1]

        # Reply "នេះ" to an Excel document (Priority 2)
        qa_msgs.clear()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_qa_gemini):
            qa_bot.handle_update({
                "message": {
                    "chat": {"id": 7777},
                    "message_id": 22,
                    "text": "នេះ",
                    "reply_to_message": {
                        "message_id": 20,
                        "document": {
                            "file_id": "BIG_XLSX",
                            "file_name": "students_120.xlsx",
                            "mime_type": excel_engine.EXCEL_MIME_TYPE,
                        },
                    },
                }
            })
        assert len(qa_msgs) == 1 and "១២០ នាក់" in qa_msgs[0][1]

        # Legacy `.xls` binary magic gives clear guidance instead of crashing
        qa_msgs.clear()
        qa_bot.handle_update({
            "message": {
                "chat": {"id": 7777},
                "message_id": 23,
                "document": {"file_id": "OLD_XLS", "file_name": "legacy.xls", "file_size": 100},
            }
        })
        assert len(qa_msgs) == 1 and ".xlsx" in qa_msgs[0][1]

        # Model list must match bot_core GeminiSolver Flash/Lite fallback chain and NEVER include gemini-2.5-pro
        assert "gemini-2.5-pro" not in excel_engine.EXCEL_MODELS
        resolved_models = excel_engine.get_excel_models(solver=cold_bot.solver)
        assert resolved_models[0] == "gemini-2.5-flash"
        assert "gemini-2.5-flash-lite" in resolved_models
        assert "gemini-2.5-pro" not in resolved_models

        called_urls = []
        def _fake_404_failover(url, **kw):
            called_urls.append(url)
            if "gemini-2.5-flash:" in url:
                r404 = MagicMock(status_code=404, text='{"error":{"code":404}}')
                return r404
            r200 = MagicMock(status_code=200)
            r200.json.return_value = {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                "is_excel_task": True,
                                "action": "answer_question",
                                "answer_kh": "សិស្សសរុប ១២០ នាក់",
                            }, ensure_ascii=False)
                        }]
                    }
                }]
            }
            return r200

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key_only"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_404_failover):
            ok_fb, plan_fb, err_fb = excel_engine.plan_excel_updates_with_gemini(
                user_text="មានសិស្សប៉ុន្មាននាក់?",
                template_inspection=insp,
                template_filename="students_120.xlsx",
                explicit_excel_context=True,
                api_key="fake_key_only",
                solver=cold_bot.solver,
            )
        assert ok_fb and plan_fb["action"] == "answer_question", f"Failover failed: {err_fb}"
        assert any("gemini-2.5-flash-lite" in u for u in called_urls)
        assert all("gemini-2.5-pro" not in u for u in called_urls)

        # Smart Intent Gate (Conditions 1-3): casual messages ("ហាយ", banter, homework) MUST NEVER be hijacked
        # by Excel Mode even when `last_excel_file_id` is present in state!
        qa_msgs.clear()
        qa_docs.clear()
        solver_mock_replies = []
        qa_bot.solver.solve = lambda **kw: (solver_mock_replies.append(kw.get("prompt")) or (True, "ហាយ! បងទៅណាបាត់ហ្នឹង?"))
        # Pre-populate active Excel state for chat 7777
        assert qa_bot.excel_state_store.get_state(7777) is not None
        with patch("excel_engine.http_post", side_effect=AssertionError("excel_engine MUST NOT be called for casual chat!")):
            qa_bot.handle_update({"message": {"chat": {"id": 7777}, "message_id": 24, "text": "ហាយ"}})
            qa_bot.handle_update({"message": {"chat": {"id": 7777}, "message_id": 25, "text": "ញ៉ាំបាយហើយនៅ?"}})
            qa_bot.handle_update({"message": {"chat": {"id": 7777}, "message_id": 26, "text": "ដោះស្រាយលំហាត់ 2x+4=10"}})
        assert len(solver_mock_replies) == 3 and "ហាយ" in solver_mock_replies[0]
        assert any("បងទៅណាបាត់ហ្នឹង" in m[1] for m in qa_msgs)

        # Trigger 3: Google Sheets URL (`docs.google.com/spreadsheets/...`) fetches & inspects/answers cleanly
        qa_msgs.clear()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key_only"}, clear=False), \
             patch("excel_engine.requests.get", return_value=MagicMock(status_code=200, content=big_bytes)), \
             patch("excel_engine.http_post", side_effect=_fake_qa_gemini):
            qa_bot.handle_update({
                "message": {
                    "chat": {"id": 7777},
                    "message_id": 27,
                    "text": "https://docs.google.com/spreadsheets/d/SHEET123ABC/edit#gid=0 មានសិស្សប៉ុន្មាននាក់?",
                }
            })
        assert len(qa_msgs) == 1 and "១២០ នាក់" in qa_msgs[0][1]

        # Verify excel_engine prompt restores original bot persona & forbids robotic "ជំនួយការវិភាគទិន្នន័យ Excel"
        captured_sys = []
        def _fake_capture_prompt(url, **kw):
            captured_sys.append(kw.get("json", {}).get("systemInstruction", {}).get("parts", [{}])[0].get("text", ""))
            return _fake_qa_gemini(url, **kw)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key_only"}, clear=False), \
             patch("excel_engine.http_post", side_effect=_fake_capture_prompt):
            excel_engine.plan_excel_updates_with_gemini(
                user_text="មានសិស្សប៉ុន្មាននាក់?",
                template_inspection=insp,
                template_filename="students_120.xlsx",
                explicit_excel_context=True,
                api_key="fake_key_only",
                solver=cold_bot.solver,
                chat_id=4444,
            )
        assert captured_sys and "សង្សារ" in captured_sys[0]
        assert "Multimodal Excel Data Analyst" not in captured_sys[0]

    print("✓ Smart Excel Auto-Fill Engine (openpyxl, Deep Inspector, Safe Merged/Formula Writer, Photo/Voice/Text) passed.")


if __name__ == "__main__":
    print("========================================")
    print("🧪 Running Verification Tests")
    print("========================================")
    test_gemini_solver_init()
    test_chat_memory()
    test_solution_payload_codec()
    test_card_splitting()
    test_solution_html_generator()
    test_message_chunking()
    test_command_handling_mock()
    test_bot_send_photo_and_fallback()
    test_api_handler_solution_route()
    test_math_formatting()
    test_voice_service_and_bot_voice_handling()
    test_video_downloader_detection_and_handling()
    test_clean_unwanted_thai()
    test_capcut_detection_and_extraction()
    test_search_grounding_and_persistent_memory()
    test_cambodia_datetime_and_astrology_instructions()
    test_expressive_tts_and_music_notes()
    test_app_builder_live_preview_and_code_export()
    test_self_evolving_personality_and_daily_learning()
    test_ai_image_and_veo_video_generator()
    test_gemini_live_opposite_gender_voice_and_prosody()
    test_hybrid_public_and_private_video_downloader()
    test_youtube_multilayer_extractor_and_error_reasons()
    test_cambodia_weather_and_home_address()
    test_smart_dual_model_routing_and_model_command()
    test_gemini_live_miniapp_and_typewriter_streaming()
    test_auto_language_mirroring_and_multilang_tts()
    test_fullstack_ultra_fast_optimization()
    test_complete_upgrade_suite()
    test_voice_cloning_tts()
    test_excel_automation_engine()
    print("========================================")
    print("🎉 ALL TESTS PASSED SUCCESSFULLY!")
    print("========================================")
