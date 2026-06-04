import asyncio
from curl_cffi import requests

def main():
    # Attempt to load a single listing page just to see if Datadome blocks it too
    r = requests.get("https://www.immobiliare.it/annunci/112678685/", impersonate="chrome124")
    if "captcha" in r.text.lower() or "datadome" in r.text.lower():
        print("BLOCKED")
    else:
        with open("immo_single.html", "w") as f:
            f.write(r.text)
        print("SAVED", len(r.text))

main()
