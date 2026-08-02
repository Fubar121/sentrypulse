from sentrypulse.assistant import fast_voice_command


def context():
    return {
        "cpu_percent": 23.4,
        "memory": {"used_bytes": 4_000, "total_bytes": 10_000},
        "root_storage": {"used_bytes": 25_000, "total_bytes": 100_000},
        "network_bytes_per_second": {"receive": 2048, "send": 1024},
        "temperature_c": 51.2,
        "gpu": {"available": True, "temperature_c": 48.0},
        "busiest_processes": [{"name": "firefox", "cpu_percent": 12.5}],
    }


def test_briefing_is_answered_without_model():
    answer = fast_voice_command("Give me a system briefing", live_context=context())
    assert answer and "CPU is 23.4 percent" in answer
    assert "firefox" in answer


def test_common_metric_commands_are_fast_routed():
    assert "23.4 percent" in fast_voice_command("What is my CPU usage?", live_context=context())
    assert "40.0 percent" in fast_voice_command("How much RAM is used?", live_context=context())
    assert "51.2 degrees" in fast_voice_command("What is the temperature?", live_context=context())
    assert "2.0 kilobytes" in fast_voice_command("What is my network traffic?", live_context=context())


def test_open_ended_question_falls_through_to_ai():
    assert fast_voice_command("Why did this process become slow after yesterday's update?", live_context=context()) is None
