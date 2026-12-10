"""Optional Argilla 2.8 exchange. Run in an environment with argilla==2.8.0."""
import argparse
import json
from pathlib import Path


def settings(rg, packet):
    return rg.Settings(
        guidelines=packet["guidelines"],
        fields=[rg.TextField(name=name) for name in ("case_id", "packet_hash", "cohort", "evidence")],
        questions=[
            rg.LabelQuestion(name="intent", labels=packet["labels"], required=True),
            rg.TextQuestion(name="reason", required=False),
            rg.TextQuestion(name="evidence_citation", required=False),
        ],
    )


def export_responses(records):
    return {"argilla_records": [
        {"fields": record.fields.to_dict(), "responses": [
            {"question_name": answer.question_name, "user_id": str(answer.user_id),
             "status": answer.status, "value": answer.value} for answer in record.responses
        ]} for record in records
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "download"])
    parser.add_argument("workspace")
    parser.add_argument("dataset")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    import argilla as rg
    client = rg.Argilla()
    if args.action == "create":
        packet = json.loads(args.file.read_text(encoding="utf-8"))
        records = [rg.Record(**record) for record in packet["records"]]
        dataset = rg.Dataset(name=args.dataset, workspace=args.workspace, client=client,
                             settings=settings(rg, packet)).create()
        dataset.records.log(records)
    else:
        dataset = client.datasets(name=args.dataset, workspace=args.workspace)
        if dataset is None:
            raise ValueError("Unknown Argilla dataset")
        data = export_responses(dataset.records(with_responses=True))
        content = json.dumps(data, ensure_ascii=False, indent=2)
        with args.file.open("x", encoding="utf-8") as output:
            output.write(content)


if __name__ == "__main__":
    main()
