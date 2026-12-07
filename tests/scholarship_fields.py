"""Synthetic payment tables made from the mock receipt keep the receipt's scholarship field
(scholarship_amount). A tuition_payment_table reads 감면·직접지급 in two columns instead
(document-ai schemas/tuition_payment_table.yaml), and the review worker takes the deductible amount
from those (app/worker/review_inputs.SCHOLARSHIP_FIELDS). This adds them: 감면 = the receipt's
scholarship amount, 직접지급 = an explicit 0 printed on the table."""
import copy


def as_payment_table_scholarship(extraction: dict, review: dict, *, direct: int = 0) -> None:
    for part in (extraction, review):
        fields = part["fields"]
        base = fields["scholarship_amount"]
        fields["scholarship_reduction"] = copy.deepcopy(base)
        fields["scholarship_direct"] = {**copy.deepcopy(base), "raw_value": f"{direct:,}",
                                        "normalized_value": direct}
