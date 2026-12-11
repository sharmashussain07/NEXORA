import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)

from backend import core


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
REPORTS_DIR = ROOT / "reports"
LABELS = ["same", "paraphrase", "opposing", "unrelated"]
TFIDF_THRESHOLD = core.TFIDF_SIMILARITY_THRESHOLD
SEMANTIC_THRESHOLD = core.SEMANTIC_THRESHOLD
OPPOSITION_THRESHOLD = core.SEMANTIC_OPPOSITION_THRESHOLD


def load_splits():
    splits = {}
    seen_ids = set()
    for split_name in ("train", "dev", "test"):
        path = DATA_DIR / f"{split_name}.csv"
        with path.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        if not rows:
            raise ValueError(f"{split_name} data split is empty")
        for row in rows:
            if row["pair_id"] in seen_ids:
                raise ValueError(f"Dataset pair appears in multiple splits: {row['pair_id']}")
            seen_ids.add(row["pair_id"])
            if row["label"] not in LABELS:
                raise ValueError(f"Invalid ground-truth label in {row['pair_id']}")
        splits[split_name] = rows
    all_rows = [row for rows in splits.values() for row in rows]
    if len(all_rows) != 40:
        raise ValueError(f"Expected 40 labelled pairs, found {len(all_rows)}")
    counts = {label: sum(row["label"] == label for row in all_rows) for label in LABELS}
    if counts != {label: 10 for label in LABELS}:
        raise ValueError(f"Expected 10 examples per label, found {counts}")
    return splits


def _label(relation):
    if relation == "similar":
        return "paraphrase"
    if relation == "undetermined":
        return "unrelated"
    return relation


def _metrics(expected, predictions):
    return {
        "accuracy": float(accuracy_score(expected, predictions)),
        "precision_macro": float(precision_score(
            expected, predictions, labels=LABELS, average="macro", zero_division=0
        )),
        "recall_macro": float(recall_score(
            expected, predictions, labels=LABELS, average="macro", zero_division=0
        )),
        "f1_macro": float(f1_score(
            expected, predictions, labels=LABELS, average="macro", zero_division=0
        )),
        "classification_report": classification_report(
            expected, predictions, labels=LABELS, output_dict=True, zero_division=0
        ),
        "confusion_matrix": confusion_matrix(
            expected, predictions, labels=LABELS
        ).tolist(),
    }


def _draw_confusion_matrix(matrix, filename, title):
    figure, axis = plt.subplots(figsize=(6, 5))
    axis.imshow(matrix, cmap="Blues")
    axis.set_xticks(range(len(LABELS)), LABELS, rotation=25, ha="right")
    axis.set_yticks(range(len(LABELS)), LABELS)
    axis.set_xlabel("Predicted")
    axis.set_ylabel("Ground truth")
    axis.set_title(title)
    for row in range(len(LABELS)):
        for column in range(len(LABELS)):
            axis.text(column, row, str(matrix[row][column]), ha="center", va="center")
    figure.tight_layout()
    figure.savefig(REPORTS_DIR / filename, dpi=150)
    plt.close(figure)


def evaluate(write_reports=True):
    splits = load_splits()
    train_rows = splits["train"]
    dev_rows = splits["dev"]
    test_rows = splits["test"]
    expected = [row["label"] for row in test_rows]

    training_texts = [
        text
        for row in train_rows
        for text in (row["claim_a"], row["claim_b"])
    ]
    vectorizer = TfidfVectorizer(
        lowercase=True,
        stop_words="english",
        ngram_range=(1, 2),
    )
    vectorizer.fit(training_texts)
    tfidf_predictions = []
    tfidf_scores = []
    for row in test_rows:
        vectors = vectorizer.transform([row["claim_a"], row["claim_b"]])
        score = float(vectors[0].dot(vectors[1].T).toarray()[0, 0])
        relation = core.classify_claim_pair(
            row["claim_a"], row["claim_b"], semantic_score=None, tfidf_score=score
        )["relation"]
        tfidf_scores.append(score)
        tfidf_predictions.append(_label(relation))
    tfidf_metrics = _metrics(expected, tfidf_predictions)

    test_texts = [
        text
        for row in test_rows
        for text in (row["claim_a"], row["claim_b"])
    ]
    semantic_vectors = core.generate_embeddings(test_texts)
    semantic_metrics = None
    semantic_status = core.semantic_status()
    if semantic_vectors is not None:
        predictions = []
        scores = []
        for index, row in enumerate(test_rows):
            score = core.cosine_similarity(
                semantic_vectors[index * 2],
                semantic_vectors[index * 2 + 1],
            )
            tfidf_score = tfidf_scores[index]
            relation = core.classify_claim_pair(
                row["claim_a"],
                row["claim_b"],
                semantic_score=score,
                tfidf_score=tfidf_score,
            )["relation"]
            scores.append(score)
            predictions.append(_label(relation))
        semantic_metrics = _metrics(expected, predictions)

    results = {
        "dataset": "evaluation/data/{train,dev,test}.csv",
        "pair_count": sum(len(rows) for rows in splits.values()),
        "split_counts": {name: len(rows) for name, rows in splits.items()},
        "test_category_counts": {
            label: expected.count(label) for label in LABELS
        },
        "evaluation_split": "test",
        "thresholds": {
            "tfidf_similarity": TFIDF_THRESHOLD,
            "tfidf_opposition": core.TFIDF_OPPOSITION_THRESHOLD,
            "semantic_similarity": SEMANTIC_THRESHOLD,
            "semantic_opposition": OPPOSITION_THRESHOLD,
        },
        "training_and_development": {
            "training_pairs_used_for_tfidf_vocabulary": len(train_rows),
            "development_pairs_reserved_for_threshold_review": len(dev_rows),
            "thresholds_tuned_on_test": False,
        },
        "limitations": (
            "This is a small, hand-authored dataset. Test metrics describe only these "
            "16 held-out examples and do not establish real-world generalization. "
            "Sentence Transformer is a pretrained model; these examples are not used "
            "to train it or tune its thresholds."
        ),
        "tfidf_baseline": tfidf_metrics,
        "sentence_transformer": {
            "model": core.SEMANTIC_MODEL,
            "available": semantic_vectors is not None,
            "status": semantic_status["error"],
            "metrics": semantic_metrics,
        },
    }

    if write_reports:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        _draw_confusion_matrix(
            tfidf_metrics["confusion_matrix"],
            "confusion_matrix_tfidf.png",
            "TF-IDF baseline / held-out test",
        )
        if semantic_metrics is not None:
            _draw_confusion_matrix(
                semantic_metrics["confusion_matrix"],
                "confusion_matrix_sentence_transformer.png",
                "Sentence Transformer / held-out test",
            )
        (REPORTS_DIR / "results.json").write_text(
            json.dumps(results, indent=2), encoding="utf-8"
        )
        report = [
            "# Claim similarity evaluation",
            "",
            "Metrics below are computed from the 16-pair held-out test split only.",
            "The 12 training examples fit the TF-IDF vocabulary; 12 development examples "
            "are reserved for future threshold review. No threshold was tuned on the test set.",
            "",
            "| Model | Accuracy | Macro precision | Macro recall | Macro-F1 |",
            "|---|---:|---:|---:|---:|",
            (
                f"| TF-IDF baseline | {tfidf_metrics['accuracy']:.3f} | "
                f"{tfidf_metrics['precision_macro']:.3f} | "
                f"{tfidf_metrics['recall_macro']:.3f} | {tfidf_metrics['f1_macro']:.3f} |"
            ),
            (
                "| Sentence Transformer | Unavailable | Unavailable | Unavailable | Unavailable |"
                if semantic_metrics is None
                else (
                    f"| Sentence Transformer | {semantic_metrics['accuracy']:.3f} | "
                    f"{semantic_metrics['precision_macro']:.3f} | "
                    f"{semantic_metrics['recall_macro']:.3f} | {semantic_metrics['f1_macro']:.3f} |"
                )
            ),
            "",
            "Per-class precision, recall and F1, and confusion matrices are in `results.json`.",
            "",
            "Limitations: this small, hand-authored test set is not proof of broad real-world "
            "generalization. Similarity is not proof of agreement, truth, or misinformation.",
        ]
        (REPORTS_DIR / "comparison_report.md").write_text(
            "\n".join(report) + "\n", encoding="utf-8"
        )
    return results


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
