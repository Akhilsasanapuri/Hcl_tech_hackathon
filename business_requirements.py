
import json
import argparse
from Invoice_Parsing import extract_text, extract_features


def check_invoice(data):
    issues = []
    line_haul = data.get("Line haul") 
    fuel = data.get("Fuel surcharge") 
    extra = data.get("Other charges") or 0
    gst = data.get("GST")
    total = data.get("Invoice total") 

    if fuel > line_haul * 0.08 :
        issues.append("Fuel surcharge is above the allowed 8%")

    taxable_amount = line_haul + fuel + extra
    expected_gst = round(taxable_amount * 0.18, 2)

    if abs(gst - expected_gst) > 1:
        issues.append("GST amount mismatch at 18%")

    expected_total = taxable_amount + gst
    if total != expected_total:
        issues.append("Invoice total does not match the sum of charges")

    return {
        "invoice": data.get("Invoice number"),
        "vendor": data.get("Vendor"),
        "status": "FLAGGED" if issues else "PASS",
        "issues": issues
    }



if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--pdf", required=True, help="Path to invoice PDF")
    args = parser.parse_args()

    text = extract_text(args.pdf)
    invoice = extract_features(text)

    result = check_invoice(invoice)
    print(json.dumps(result, indent=4))

