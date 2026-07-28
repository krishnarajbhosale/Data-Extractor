# `parts.json` — output contract

This file is the only contract between this tool and whatever consumes the price book
later. Treat it as stable; additive changes only.

## Top level

```json
{
  "generated_at": "2026-07-27T10:04:11",
  "source_invoice_count": 41,
  "part_count": 312,
  "layer2_available": true,
  "parts": [ /* Part objects, sorted by part_code */ ]
}
```

## Part object

```json
{
  "part_code": "VYC-00189B",
  "part_name_en": "CONCHOID ROLLER 8\"",
  "part_name_ru": "Ролик ведущий",
  "machine_type": "SL-62",
  "current_rate_inr": 403.86,
  "current_rate_date": "2026-02-18",
  "image": "images/vyc-00189b.png",
  "verified_by": ["arithmetic", "vision_second_read"],
  "rate_history": [
    { "date": "2023-04-18", "rate": 392.00, "ref": "JI/CP/2324/001/Rev" },
    { "date": "2026-02-18", "rate": 403.86, "ref": "JI/CP/2526/033" }
  ]
}
```

### Field rules

| Field | Type | Rule |
|---|---|---|
| `part_code` | string | Homoglyph-normalised to Latin (see below). Unique across the file — it is the primary key. |
| `part_name_en` | string | Latin-script portion of the bilingual name cell. May be `""` if the invoice gave only Russian. |
| `part_name_ru` | string | Cyrillic-script portion. May be `""`. |
| `machine_type` | string \| null | e.g. `SL-62`, `FX-8.0`. `null` when the layout has no machine column. |
| `current_rate_inr` | number | Rate from the **most recent invoice date** the part appears on — not the highest, not the last file processed. |
| `current_rate_date` | string | ISO `YYYY-MM-DD`, the date of that invoice. |
| `image` | string \| null | Repo-relative path, or `null` if no image was extracted. |
| `verified_by` | string[] | Always contains `"arithmetic"`. See the table below for the other values. |
| `rate_history` | object[] | Every accepted reading, ascending by date. One entry per (date, ref) the part appeared on. |

### What `verified_by` means

| Value | Meaning |
|---|---|
| `arithmetic` | Always present. `rate × quantity = total` held, and the invoice's line totals reconciled to its page-1 Basic Ex-Works figure. |
| `vision_second_read` | The row was read a second time from the page image by the local vision model, and that independent read **agreed** with the text read. Strongest case: two witnesses. |
| `vision_read` | The row's **only** read came from the vision model, because the annexure page is a scan with no text layer. It was admitted by the same arithmetic gate, corroborated across two different render resolutions, and its part code matched one already established from a text-based invoice. One witness, heavily constrained. |

A record carrying `vision_read` rests on a scan. If you are spot-checking `parts.json`
by eye, check those rows first — they are the ones where no text layer existed to
verify against.

### Part code normalisation

Part codes in the source PDFs contain Cyrillic characters that are visually identical to
Latin ones — confirmed in invoice `JI/CP/2526/033`, where `VYC-00245С`, `Z3U-02113А` and
`VYC-00478В` each carry one Cyrillic letter mid-code. Left unnormalised these would
create phantom duplicate parts that never merge with their Latin twins.

`part_code` is therefore always the **Latin-normalised** form. The raw bytes as read are
retained in the per-row audit trail and in `review.csv`, never silently discarded.

## `review.csv`

Columns, in order:

`source_file, invoice_ref, item_no, part_code, reason, layer1_read, layer2_read`

- `reason` is a human-readable sentence, never a bare code.
- `layer1_read` / `layer2_read` are JSON blobs of the field values each layer produced.
  `layer2_read` is empty when Layer 2 did not run on that row.

## Guarantees

1. A part appears in `parts.json` **only** if every reading behind it passed the Layer-1
   arithmetic and completeness gate. There is no best-guess fallback path into this file.
2. A row that fails any check appears in `review.csv` with the specific reason, and does
   not contribute to `parts.json`.
3. Layer 2 can only ever *withhold* acceptance or add `"vision_second_read"` to
   `verified_by`. It cannot introduce a number of its own into the output.
