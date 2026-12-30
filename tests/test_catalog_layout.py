"""Check the generated pipe table before PDF and HTML rendering."""

from fractiskills.publication import _skill_catalog_table


def test_source_column_has_room_for_the_full_fixture_address() -> None:
    url = "http://127.0.0.1:65535/reader.html?id=doc1"
    analysis = {
        "inventory": {"discovered_pages": 1},
        "skills": {
            "count": 1,
            "total_words": 320,
            "records": [
                {"area": "Core", "skill": "Reader-Doc1", "source_urls": [url], "word_count": 320}
            ],
        },
    }
    header, divider, row, footer = _skill_catalog_table(analysis).splitlines()
    assert header == "| Section | Skill | Source page | Words |"
    widths = [len(cell.strip()) for cell in divider.strip("|").split("|")]
    assert len(widths) == 4 and widths[2] > sum(widths) / 2
    assert row == f"| Core | Reader-Doc1 | {url} | 320 |"
    assert footer == "| **Total** | **1** | **1** | **320** |"
