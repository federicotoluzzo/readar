import asyncio
from PIL import Image
from analyzer import _call_gemini_sync

def main():
    img = Image.new('RGB', (100, 100), color = 'red')
    res = _call_gemini_sync([img])
    print("Result:", res)

main()
