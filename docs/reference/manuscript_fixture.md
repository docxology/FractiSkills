# Frozen manuscript fixture

Fixture v1 records an offline render of the current manuscript from the
synthetic site defined in [`tests/conftest.py`](../../tests/conftest.py). The
producer used signed FractiSkills revision
`492478466e98601eb11c6b84946de02d6ec50410` and Skillarum
`f1c0cfa1ab2afb8f32d8172b1c4053fea6628806` with the committed lock. The captured
site had five discovered pages, five published skills, 1,502 skill words and
two successful augmentation requests. All site requests used loopback.
[Signed source](https://github.com/docxology/FractiSkills/tree/492478466e98601eb11c6b84946de02d6ec50410) · [Historical live survey](../release_evidence.md)

The archive contains the 49 used manuscript values, 13 caption values, 13
visualization PNGs, the generated cover, and the bound chapters. Its manifest
records the byte size and SHA-256 of each of the 41 input files and the original
fixture observation window. A new producer run can record a different
loopback port and observation window. [Archive](fixtures/fractiskills-v1.tar.gz) · [Manifest](fixtures/fractiskills-v1.json)

## Render the frozen inputs

Use the [pinned Template setup](../quickstart.md#pinned-template-render) through
registration of a disposable FractiSkills checkout under
`projects/working/FractiSkills`. Run these commands from the Template root with
an empty project output location. The prepared reader consumes the archived
values and images directly.

```sh
project=projects/working/FractiSkills
bundle="$project/docs/reference/fixtures/fractiskills-v1.tar.gz"
printf '%s  %s\n' \
    e3a64916410d196bc2ccbc7992bbf2a37b2dc4b1417d387d29aac02c3d36c2aa "$bundle" \
    | sha256sum --check -
tar -xzf "$bundle" -C "$project"
export SOURCE_DATE_EPOCH=1796301552 TEMPLATE_DETERMINISTIC=1 TZ=UTC
export TEMPLATE_EXECUTION_MODE=core TEMPLATE_SKIP_LINK_SYNC=1
uv run --no-sync python scripts/pipeline/stage_03_render.py \
    --project working/FractiSkills --skip-manuscript-hydration
uv run --no-sync python scripts/pipeline/stage_04_validate.py \
    --project working/FractiSkills
```

Pinned Template `87704feae0a4490ef7dad9c931d268e8c30273c2` produced a 26-page
combined PDF and 14 HTML files, including `index.html`. The PDF and combined
HTML both carry the fixture-only scope statement. Stage 04 passed nine checks
and wrote `output/reports/rendered_provenance.json`. [Input and reader digests](fixtures/fractiskills-v1.json)
