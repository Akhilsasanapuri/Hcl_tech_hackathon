
import pymupdf
import re
import json

labels = [
    "Vendor","Invoice number","Invoice date",
    "PO number","Shipment ID","Quantity","Unit rate",
    "Line haul","Fuel surcharge","Subtotal","GST","Invoice total",
    "Vendor note"
]

numeric_fields = [
    "Quantity", "Unit rate", "Line haul",
    "Fuel surcharge", "Subtotal", "GST",
    "Invoice total"
]

def extract_text(pdf_path):
    doc = pymupdf.open(pdf_path)
    text = ""
    for page in doc:
        text += page.get_text("text") + "\n"
    doc.close()
    return text


def extract_features(text):
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    features = {}
    for i, line in enumerate(lines):
        if line in labels and i + 1 < len(lines):
            features[line] = lines[i + 1]
    for field in numeric_fields:
        if field in features:
            value = re.sub(r"[^0-9.]", "", features[field])
            features[field] = float(value) if value else None
    features["Document type"] = lines[0] if lines else None
    return features


def process_pdf(pdf_path):
    text = extract_text(pdf_path)
    result = extract_features(text)

    return json.dumps(result, indent=4)


if __name__ == "__main__":
    result = process_pdf("BL-118.pdf")
    print(result)
