import asyncio
from curl_cffi import requests

def main():
    r = requests.get("https://www.immobiliare.it/vendita-case/roma/?prezzoMinimo=0&prezzoMassimo=500000&superficie[min]=50", impersonate="chrome124")
    if "captcha" in r.text.lower() or "datadome" in r.text.lower():
        print("BLOCKED")
    else:
        with open("immo.html", "w") as f:
            f.write(r.text)
        print("SAVED")

main()
