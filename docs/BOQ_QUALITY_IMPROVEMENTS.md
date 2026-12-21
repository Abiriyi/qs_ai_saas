# BoQ quality improvements

## Explainable AI pricing

New AI-priced items retain a rate build-up in `BoQItem.rate_explanation`: direct cost components and their stated basis, direct subtotal, overhead and profit, taxes, total unit rate, pricing date, location, assumptions, and the model's confidence. The pricing review page displays this information with the item. If an existing or manually priced item has no build-up, the page says so rather than inventing one.

The build-up is checked for arithmetic consistency before it is accepted. AI pricing is still an estimate from model knowledge; no live supplier quote or market feed is consulted. The evidence note says this explicitly. A QS should verify local rates and tax treatment before issue. Set a project's location on each pricing request/item where possible; when none is supplied, the estimate is labeled `Nigeria (location not specified)`.

## Measure against QS work

Create a second BoQ in the same project containing the QS-prepared reference items, with descriptions, units, quantities, rates, and amounts checked. The reference BoQ can be entered through Django admin by creating the BoQ, its sections, and items. Then run:

```sh
python manage.py evaluate_boqs --candidate <AI_BOQ_UUID> --reference <QS_REFERENCE_BOQ_UUID>
```

The command prints and stores a `BoQEvaluationRun` in Django admin. It reports item precision/recall/F1, average description similarity, quantity/rate/amount percentage errors, total-value error, quantity-formula coverage and arithmetic accuracy, and the unmatched or uncovered items. The default matching threshold is `0.72`; set `--threshold 0.8` to require stronger text/reference similarity.

Matching is deterministic and greedy, using normalized descriptions, sections, item numbers, source references, and exact normalized units. It is a review aid: ambiguous or split/combined QS items can be matched incorrectly, and the threshold should be checked against representative projects. Compare BoQs for the same project and organization only. Percentage errors are omitted when the QS reference value is zero.

## Retained drawing evidence

Groq vision reads visible drawing text/dimensions and electrical, plumbing, sanitary, fire, and mechanical symbols from overlapping page regions, normally two crops per request. Symbol legend entries are kept separate from counted plan occurrences; ambiguous counts become clarifications. Empty or unmatchable batch responses are split into single-crop requests; an empty single-crop response is retried once. Each crop and its structured extraction are retained as `DrawingEvidence`; generated BoQ items and clarifications can reference those evidence IDs. The extraction version is part of the cache key, so this symbol-inventory update reprocesses older crops once. The review page links an item to its crop through an authenticated, organization-scoped view. Completed page regions are reused on a task retry, and crop images are removed when their evidence rows or source documents are deleted.

The visual extraction is evidence capture, not an independent quantity survey: the model can misread faint, rotated, dense, or low-resolution drawings. It is configured by `BOQ_VISION_MAX_PAGES`; each processed page retains four PNG crops, so storage grows with drawing page count. Check the cited crop and original drawing before relying on an extracted dimension.
