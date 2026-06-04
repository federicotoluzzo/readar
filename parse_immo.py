import json
import re

with open("/home/fuffo/readar/immo_real.html", "r") as f:
    html = f.read()

match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
if match:
    data = json.loads(match.group(1))
    queries = data.get("props", {}).get("pageProps", {}).get("dehydratedState", {}).get("queries", [])
    for q in queries:
        if q.get("queryKey") and q["queryKey"][0] == "real-estate-list":
            results = q.get("state", {}).get("data", {}).get("results", [])
            for res in results[:1]:
                print(json.dumps(res, indent=2))
