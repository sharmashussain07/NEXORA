# Claim similarity evaluation

Metrics below are computed from the 16-pair held-out test split only.
The 12 training examples fit the TF-IDF vocabulary; 12 development examples are reserved for future threshold review. No threshold was tuned on the test set.

| Model | Accuracy | Macro precision | Macro recall | Macro-F1 |
|---|---:|---:|---:|---:|
| TF-IDF baseline | 0.750 | 0.625 | 0.750 | 0.667 |
| Sentence Transformer | 0.875 | 0.900 | 0.875 | 0.861 |

Per-class precision, recall and F1, and confusion matrices are in `results.json`.

Limitations: this small, hand-authored test set is not proof of broad real-world generalization. Similarity is not proof of agreement, truth, or misinformation.
