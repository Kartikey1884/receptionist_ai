import asyncio
# pyrefly: ignore [missing-import]
import edge_tts

async def test():
    text = 'कि इसमें ऐज यूज़ किया है क्या? मैंने कुछ नहीं दिप्ती सर का कोट है।'
    try:
        communicate = edge_tts.Communicate(text, 'en-US-JennyNeural')
        await communicate.save('test.mp3')
        print('done')
    except Exception as e:
        print('error:', e)

asyncio.run(test())
