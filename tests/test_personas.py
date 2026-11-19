"""Tests for simulated student personas and inbox traffic generation."""
from eval.personas import get_personas, generate_persona_traffic


def test_five_personas_defined():
    personas = get_personas()
    assert len(personas) == 5
    assert "bosco" in personas
    assert "emily" in personas
    assert "kevin" in personas
    assert "wing" in personas
    assert "alex" in personas

    for key, p in personas.items():
        assert "name" in p
        assert "programme" in p
        assert "year" in p
        assert "interests" in p


def test_persona_traffic_generation():
    traffic = generate_persona_traffic("bosco")
    assert len(traffic) >= 10
    # Checks academic deadlines exist in traffic
    has_academic = any("lab" in item["title"].lower() or "challenge" in item["title"].lower() for item in traffic)
    assert has_academic is True

    # Checks promos exist in traffic
    has_promo = any(item.get("is_promo") for item in traffic)
    assert has_promo is True
