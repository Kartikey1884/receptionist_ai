import os
import json
import base64
import asyncio
import websockets
import httpx
from fastapi import FastAPI, WebSocket, Request, Body, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.websockets import WebSocketDisconnect
from dotenv import load_dotenv
from models import CallRequest
from temp_prompt import REAL_ESTATE_PROMPT
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
# pyrefly: ignore [missing-import]
from twilio.twiml.voice_response import VoiceResponse, Connect
# pyrefly: ignore [missing-import]
from twilio.rest import Client
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()
TWILLIO_HOST = os.getenv('TWILLIO_HOST', 'localhost')
print(f"TWILLIO_HOST: {TWILLIO_HOST}")

# Configuration
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
PORT = int(os.getenv('PORT', 8000))
SYSTEM_MESSAGE = REAL_ESTATE_PROMPT
VOICE = 'alloy'
LOG_EVENT_TYPES = [
    'error', 'response.content.done', 'rate_limits.updated',
    'response.done', 'input_audio_buffer.committed',
    'input_audio_buffer.speech_stopped', 'input_audio_buffer.speech_started',
    'session.created'
]
SHOW_TIMING_MATH = False

# Add these to your environment variables
TWILIO_ACCOUNT_SID = os.getenv('TWILIO_ACCOUNT_SID')
TWILIO_AUTH_TOKEN = os.getenv('TWILIO_AUTH_TOKEN')
TWILIO_PHONE_NUMBER = os.getenv('TWILIO_PHONE_NUMBER')
GROQ_API_KEY = os.getenv('GROQ_API_KEY')
GROQ_MODEL = os.getenv('GROQ_MODEL', 'llama-3.1-8b-instant')
GROQ_MAX_TOKENS = int(os.getenv('GROQ_MAX_TOKENS', '100'))
GROQ_RETRY_LIMIT = int(os.getenv('GROQ_RETRY_LIMIT', '3'))
GROQ_RETRY_BASE_SECONDS = float(os.getenv('GROQ_RETRY_BASE_SECONDS', '2.0'))

CARTESIA_API_KEY = os.getenv('CARTESIA_API_KEY')
CARTESIA_VOICE_ID = os.getenv('CARTESIA_VOICE_ID')

# Ensure Cartesia credentials are provided
if not CARTESIA_API_KEY:
    raise RuntimeError('CARTESIA_API_KEY is not set in the environment. Please add it to .env')
if not CARTESIA_VOICE_ID:
    raise RuntimeError('CARTESIA_VOICE_ID is not set in the environment. Please add it to .env')

CHAT_PROVIDER = os.getenv('CHAT_PROVIDER', 'openai').lower()
OPENAI_CHAT_MODEL = os.getenv('OPENAI_CHAT_MODEL', 'gpt-4')
OPENAI_MAX_TOKENS = int(os.getenv('OPENAI_MAX_TOKENS', '120'))
OPENAI_RETRY_LIMIT = int(os.getenv('OPENAI_RETRY_LIMIT', '3'))
OPENAI_RETRY_BASE_SECONDS = float(os.getenv('OPENAI_RETRY_BASE_SECONDS', '2.0'))

async def call_openai_chat(client: httpx.AsyncClient, messages: list[dict[str, str]]) -> httpx.Response:
    openai_url = "https://api.openai.com/v1/chat/completions"
    openai_headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "Content-Type": "application/json",
    }
    openai_payload = {
        "model": OPENAI_CHAT_MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": OPENAI_MAX_TOKENS,
    }

    for attempt in range(1, OPENAI_RETRY_LIMIT + 1):
        response = await client.post(openai_url, headers=openai_headers, json=openai_payload, timeout=20.0)
        if response.status_code == 200:
            return response

        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            try:
                wait_seconds = float(retry_after)
            except (TypeError, ValueError):
                wait_seconds = OPENAI_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
            wait_seconds = max(wait_seconds, OPENAI_RETRY_BASE_SECONDS)
            print(f"OpenAI rate limit hit on attempt {attempt}. Waiting {wait_seconds}s before retry.")
            if attempt == OPENAI_RETRY_LIMIT:
                return response
            await asyncio.sleep(wait_seconds)
            continue

        if 500 <= response.status_code < 600 and attempt < OPENAI_RETRY_LIMIT:
            wait_seconds = OPENAI_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
            print(f"OpenAI server error {response.status_code} on attempt {attempt}. Retrying in {wait_seconds}s.")
            await asyncio.sleep(wait_seconds)
            continue

        return response

    return response

async def call_groq_chat(client: httpx.AsyncClient, messages: list[dict[str, str]]) -> httpx.Response:

    gpt_url = "https://api.groq.com/openai/v1/chat/completions"
    gpt_headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    gpt_payload = {
        "model": GROQ_MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": GROQ_MAX_TOKENS,
    }

    for attempt in range(1, GROQ_RETRY_LIMIT + 1):
        response = await client.post(gpt_url, headers=gpt_headers, json=gpt_payload, timeout=20.0)
        if response.status_code == 200:
            return response

        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")
            try:
                wait_seconds = float(retry_after)
            except (TypeError, ValueError):
                wait_seconds = GROQ_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
            wait_seconds = max(wait_seconds, GROQ_RETRY_BASE_SECONDS)
            print(f"Groq rate limit hit on attempt {attempt}. Waiting {wait_seconds}s before retry.")
            if attempt == GROQ_RETRY_LIMIT:
                return response
            await asyncio.sleep(wait_seconds)
            continue

        if 500 <= response.status_code < 600 and attempt < GROQ_RETRY_LIMIT:
            wait_seconds = GROQ_RETRY_BASE_SECONDS * (2 ** (attempt - 1))
            print(f"Groq server error {response.status_code} on attempt {attempt}. Retrying in {wait_seconds}s.")
            await asyncio.sleep(wait_seconds)
            continue

        return response

    return response

async def call_chat_api(client: httpx.AsyncClient, messages: list[dict[str, str]]) -> httpx.Response:
    if CHAT_PROVIDER == 'groq':
        return await call_groq_chat(client, messages)
    return await call_openai_chat(client, messages)

# Make sure these are set
if not all([TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER]):
    print("Warning: Missing Twilio credentials. Outbound calling will not work.")

if CHAT_PROVIDER == 'groq' and not GROQ_API_KEY:
    raise ValueError('Missing the Groq API key. Please set GROQ_API_KEY in the .env file.')

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Or specify your frontend URL for production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

if not OPENAI_API_KEY:
    raise ValueError('Missing the OpenAI API key. Please set it in the .env file.')


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.post("/voice-chat")
async def voice_chat(
    file: UploadFile = File(...),
    voice: str = Form("alloy"),
    interrupted: str = Form("false")
):
    """
    Receives WAV audio recorded from the browser,
    transcribes it using Sarvam AI STT,
    generates a text response using OpenAI GPT,
    and synthesizes the response using Edge TTS.
    """
    # Create static directory if not exists
    os.makedirs("static", exist_ok=True)
    
    audio_bytes = await file.read()
    print(f"Received uploaded audio bytes: {len(audio_bytes)}")
    # Sarvam STT limit: 30 seconds (~2.5 MB for PCM WAV). Enforce limit to avoid API error.
    MAX_AUDIO_BYTES = 2_500_000  # Approximate size for 30 sec audio.
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return JSONResponse(
            status_code=400,
            content={"error": "Uploaded audio exceeds 30 seconds limit. Please record a shorter message."}
        )
    if not audio_bytes or len(audio_bytes) < 50:
        return JSONResponse(
            status_code=400,
            content={"error": "Uploaded audio is empty or invalid. Please try again."}
        )
        
    # 2. Call Sarvam AI STT to transcribe the WAV audio
    sarvam_url = "https://api.sarvam.ai/speech-to-text"
    sarvam_api_key = "sk_v7rvaldq_66csiPwzIBvBegYzUeefX7hm"
    
    transcript = ""
    async with httpx.AsyncClient() as client:
        try:
            files = {"file": ("audio.wav", audio_bytes, "audio/wav")}
            headers = {"api-subscription-key": sarvam_api_key}
            response = await client.post(sarvam_url, headers=headers, files=files, timeout=30.0)
                
            if response.status_code == 200:
                transcript = response.json().get("transcript", "").strip()
                print(f"Sarvam STT Transcript: {transcript}")
            else:
                print(f"Sarvam AI STT error: {response.status_code} - {response.text}")
                return JSONResponse(
                    status_code=response.status_code,
                    content={"error": f"STT failed: {response.text}"}
                )
        except Exception as e:
            print(f"Exception calling Sarvam AI: {str(e)}")
            return JSONResponse(
                status_code=500,
                content={"error": f"Error contacting STT: {str(e)}"}
            )
            
    if not transcript:
        return JSONResponse(
            status_code=400,
            content={"error": "Could not capture your speech. Please speak louder/clearer."}
        )
        
    is_interrupted = str(interrupted).lower() in ["1", "true", "yes"]
    user_prompt = transcript
    if is_interrupted:
        user_prompt = (
            "The user interrupted the previous response. "
            "Acknowledge that interruption politely, then answer the latest query: "
            f"{transcript}"
        )

    # 3. Call Chat Completions with Streaming
    async def event_generator():
        # Yield transcript first
        yield f"data: {json.dumps({'type': 'transcript', 'text': transcript})}\n\n"

        gpt_response_text = ""
        messages = [
            {"role": "system", "content": SYSTEM_MESSAGE},
            {"role": "user", "content": user_prompt}
        ]
        
        try:
            async with httpx.AsyncClient() as client:
                if CHAT_PROVIDER == 'groq':
                    gpt_url = "https://api.groq.com/openai/v1/chat/completions"
                    gpt_headers = {
                        "Authorization": f"Bearer {GROQ_API_KEY}",
                        "Content-Type": "application/json",
                    }
                    gpt_payload = {
                        "model": GROQ_MODEL,
                        "messages": messages,
                        "temperature": 0.7,
                        "max_tokens": GROQ_MAX_TOKENS,
                        "stream": True,
                    }
                else:
                    gpt_url = "https://api.openai.com/v1/chat/completions"
                    gpt_headers = {
                        "Authorization": f"Bearer {OPENAI_API_KEY}",
                        "Content-Type": "application/json",
                    }
                    gpt_payload = {
                        "model": OPENAI_CHAT_MODEL,
                        "messages": messages,
                        "temperature": 0.7,
                        "max_tokens": OPENAI_MAX_TOKENS,
                        "stream": True,
                    }

                async with client.stream("POST", gpt_url, headers=gpt_headers, json=gpt_payload, timeout=20.0) as response:
                    if response.status_code == 200:
                        async for line in response.aiter_lines():
                            if line.startswith("data: "):
                                data_str = line[6:]
                                if data_str.strip() == "[DONE]":
                                    break
                                try:
                                    data_json = json.loads(data_str)
                                    delta = data_json["choices"][0]["delta"].get("content", "")
                                    if delta:
                                        gpt_response_text += delta
                                        yield f"data: {json.dumps({'type': 'text_delta', 'text': delta})}\n\n"
                                except Exception as e:
                                    pass
                    elif response.status_code == 429:
                        yield f"data: {json.dumps({'type': 'error', 'text': 'Rate limit exceeded. Please try again later.'})}\n\n"
                        return
                    else:
                        yield f"data: {json.dumps({'type': 'error', 'text': f'Chat error {response.status_code}'})}\n\n"
                        return
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'text': f'Exception calling chat provider: {str(e)}'})}\n\n"
            return
            
        # 4. Validate generated text
        if not gpt_response_text:
            yield f"data: {json.dumps({'type': 'error', 'text': 'The AI response was empty. Please try again.'})}\n\n"
            return

        # 5. Generate audio via Cartesia TTS
        try:
            print(f"GPT response text before TTS: '{gpt_response_text}'")
            
            cartesia_url = "https://api.cartesia.ai/tts/bytes"
            cartesia_headers = {
                "Cartesia-Version": "2026-03-01",
                "X-API-Key": CARTESIA_API_KEY,
                "Content-Type": "application/json"
            }
            cartesia_payload = {
                "model_id": "sonic-3.5",
                "transcript": gpt_response_text,
                "voice": {
                    "mode": "id",
                    "id": CARTESIA_VOICE_ID
                },
                "output_format": {
                    "container": "wav",
                    "encoding": "pcm_s16le",
                    "sample_rate": 44100
                },
                "language": "hi",
                "generation_config": {
                    "speed": 1,
                    "volume": 1
                }
            }
            
            async with httpx.AsyncClient() as client:
                cartesia_response = await client.post(
                    cartesia_url,
                    headers=cartesia_headers,
                    json=cartesia_payload,
                    timeout=30.0
                )
                
            if cartesia_response.status_code != 200:
                raise RuntimeError(f"Cartesia API error: {cartesia_response.status_code} - {cartesia_response.text}")
                
            audio_data = cartesia_response.content
            
            if not audio_data:
                raise RuntimeError("Cartesia TTS did not produce audio data.")
            
            b64_audio = base64.b64encode(audio_data).decode("utf-8")
            data_uri = f"data:audio/wav;base64,{b64_audio}"
            
            # Finally yield the audio URL
            yield f"data: {json.dumps({'type': 'audio_url', 'url': data_uri})}\n\n"
        except Exception as e:
            print(f"Cartesia TTS synthesis exception: {str(e)}")
            yield f"data: {json.dumps({'type': 'error', 'text': f'Speech synthesis failed: {str(e)}'})}\n\n"
            
    return StreamingResponse(event_generator(), media_type="text/event-stream")



@app.get("/initial-greeting")
async def initial_greeting(voice: str = "alloy"):
    """Generate the initial Groq-based greeting from the assistant persona."""
    if not GROQ_API_KEY:
        raise ValueError('Missing the Groq API key. Please set GROQ_API_KEY in the .env file.')

    greeting_prompt = (
        "Begin the conversation with a short, friendly real estate greeting and ask one open-ended qualifying question. "
        "Keep the answer concise and conversational."
    )

    async with httpx.AsyncClient() as client:
        try:
            gpt_url = "https://api.groq.com/openai/v1/chat/completions"
            messages = [
                {"role": "system", "content": SYSTEM_MESSAGE},
                {"role": "user", "content": greeting_prompt}
            ]
            response = await call_chat_api(client, messages)
            if response.status_code == 200:
                greeting_text = response.json()["choices"][0]["message"]["content"].strip()
            elif response.status_code == 429:
                retry_after = response.headers.get('Retry-After', '10')
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "Rate limit exceeded. Please wait a few seconds and try again.",
                        "retry_after": retry_after,
                        "detail": response.text
                    }
                )
            else:
                return JSONResponse(
                    status_code=response.status_code,
                    content={"error": f"Greeting generation failed: {response.text}"}
                )
        except Exception as e:
            return JSONResponse(
                status_code=500,
                content={"error": f"Error generating initial greeting: {str(e)}"}
            )

    if not greeting_text:
        return JSONResponse(
            status_code=500,
            content={"error": "The AI greeting was empty. Please try again."}
        )

    try:
        cartesia_url = "https://api.cartesia.ai/tts/bytes"
        cartesia_headers = {
            "Cartesia-Version": "2026-03-01",
            "X-API-Key": CARTESIA_API_KEY,
            "Content-Type": "application/json"
        }
        cartesia_payload = {
            "model_id": "sonic-3.5",
            "transcript": greeting_text,
            "voice": {
                "mode": "id",
                "id": CARTESIA_VOICE_ID
            },
            "output_format": {
                "container": "wav",
                "encoding": "pcm_s16le",
                "sample_rate": 44100
            },
            "language": "hi",
            "generation_config": {
                "speed": 1,
                "volume": 1
            }
        }
        
        async with httpx.AsyncClient() as client:
            cartesia_response = await client.post(
                cartesia_url,
                headers=cartesia_headers,
                json=cartesia_payload,
                timeout=30.0
            )
            
        if cartesia_response.status_code != 200:
            raise RuntimeError(f"Cartesia API error: {cartesia_response.status_code} - {cartesia_response.text}")
            
        audio_data = cartesia_response.content
                
        if not audio_data:
            raise RuntimeError("Cartesia TTS did not produce audio data for the greeting.")
            
        b64_audio = base64.b64encode(audio_data).decode("utf-8")
        data_uri = f"data:audio/wav;base64,{b64_audio}"
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Speech synthesis for greeting failed: {str(e)}"}
        )

    return JSONResponse(
        content={
            "ai_response": greeting_text,
            "audio_url": data_uri
        }
    )


@app.api_route("/incoming-call", methods=["GET", "POST"])
async def handle_incoming_call(_: Request):
    """Handle incoming call and return TwiML response to connect to Media Stream."""

    response = VoiceResponse()
    print("voice call receiving")
    # print("response", response)

    # <Say> punctuation to improve text-to-speech flow
    response.say("Thank you for calling our real estate assistance line. I can help answer your questions about properties, provide neighborhood information, schedule viewings, or connect you with a real estate agent. Please speak clearly when prompted.")
    response.pause(length=1)
    response.say("O.K. you can start talking!")

    connect = Connect()
    print(f"Connecting to media stream: wss://{TWILLIO_HOST}/media-stream")
    connect.stream(url=f'wss://{TWILLIO_HOST}/media-stream')
    response.append(connect)
    return HTMLResponse(content=str(response), media_type="application/xml")

@app.websocket("/media-stream")
async def handle_media_stream(websocket: WebSocket):
    """Handle WebSocket connections between Twilio and OpenAI."""
    print("Client connected")
    await websocket.accept()

    async with websockets.connect(
        'wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview-2024-10-01',
        extra_headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "OpenAI-Beta": "realtime=v1"
        }
    ) as openai_ws:
        # initial ai start to talk to you according to the data you have provided here
        await initialize_session(openai_ws)

        # Connection specific state
        stream_sid = None
        latest_media_timestamp = 0
        last_assistant_item = None
        mark_queue = []
        response_start_timestamp_twilio = None

        async def receive_from_twilio():
            """Receive audio data from Twilio and send it to the OpenAI Realtime API."""
            nonlocal stream_sid, latest_media_timestamp
            try:
                async for message in websocket.iter_text():
                    data = json.loads(message)
                    if data['event'] == 'media' and openai_ws.open:
                        latest_media_timestamp = int(data['media']['timestamp'])
                        audio_append = {
                            "type": "input_audio_buffer.append",
                            "audio": data['media']['payload']
                        }
                        await openai_ws.send(json.dumps(audio_append))
                    elif data['event'] == 'start':
                        stream_sid = data['start']['streamSid']
                        print(f"Incoming stream has started {stream_sid}")
                        response_start_timestamp_twilio = None
                        latest_media_timestamp = 0
                        last_assistant_item = None
                        # Variables are used in other functions via nonlocal, so keep them
                    elif data['event'] == 'mark':
                        if mark_queue:
                            mark_queue.pop(0)
            except WebSocketDisconnect:
                print("Client disconnected.")
                if openai_ws.open:
                    await openai_ws.close()

        async def send_to_twilio():
            """Receive events from the OpenAI Realtime API, send audio back to Twilio."""
            nonlocal stream_sid, last_assistant_item, response_start_timestamp_twilio
            try:
                async for openai_message in openai_ws:
                    response = json.loads(openai_message)
                    if response['type'] in LOG_EVENT_TYPES:
                        pass
                        # print(f"Received event: {response['type']}", response)

                    if response.get('type') == 'response.audio.delta' and 'delta' in response:
                        audio_payload = base64.b64encode(base64.b64decode(response['delta'])).decode('utf-8')
                        audio_delta = {
                            "event": "media",
                            "streamSid": stream_sid,
                            "media": {
                                "payload": audio_payload
                            }
                        }
                        await websocket.send_json(audio_delta)

                        if response_start_timestamp_twilio is None:
                            response_start_timestamp_twilio = latest_media_timestamp
                            if SHOW_TIMING_MATH:
                                print(f"Setting start timestamp for new response: {response_start_timestamp_twilio}ms")

                        # Update last_assistant_item safely
                        if response.get('item_id'):
                            last_assistant_item = response['item_id']

                        await send_mark(websocket, stream_sid)
                    # Handle speech events to manage conversation flow
                    if response.get('type') == 'input_audio_buffer.speech_started':
                        print("Speech started detected.")
                        if last_assistant_item:
                            print(f"Interrupting response with id: {last_assistant_item}")
                        await handle_speech_started_event()

                    # Process speech stopped to commit the audio buffer
                    elif response.get('type') == 'input_audio_buffer.speech_stopped':
                        print("Speech stopped detected, committing audio buffer.")
                        # Commit the audio buffer to ensure AI processes the full speech
                        commit_event = {
                            "type": "input_audio_buffer.commit"
                        }
                        await openai_ws.send(json.dumps(commit_event))
            except Exception as e:
                print(f"Error receiving from OpenAI: {str(e)}")

        async def handle_speech_started_event():
            """Handle interruption when the caller's speech starts."""
            nonlocal response_start_timestamp_twilio, last_assistant_item, stream_sid, latest_media_timestamp
            print("Handling speech started event.")

            # Always truncate the current response when speech is detected
            if last_assistant_item:
                elapsed_time = 0
                if response_start_timestamp_twilio is not None:
                    elapsed_time = latest_media_timestamp - response_start_timestamp_twilio
                    if SHOW_TIMING_MATH:
                        print(f"Calculating elapsed time for truncation: {latest_media_timestamp} - {response_start_timestamp_twilio} = {elapsed_time}ms")

                truncate_event = {
                    "type": "conversation.item.truncate",
                    "item_id": last_assistant_item,
                    "content_index": 0,
                    "audio_end_ms": elapsed_time
                }
                await openai_ws.send(json.dumps(truncate_event))

                # Clear audio buffer to ensure a clean state
                await websocket.send_json({
                    "event": "clear",
                    "streamSid": stream_sid
                })

            # Reset state to prepare for user input
            mark_queue.clear()
            last_assistant_item = None
            response_start_timestamp_twilio = None



            # Wait for 2 seconds after user interruption before responding
            print("Waiting 2 seconds after user interruption...")
            await asyncio.sleep(2)

            # Force the AI to commit to listening mode
            commit_event = {
                "type": "input_audio_buffer.commit"
            }
            await openai_ws.send(json.dumps(commit_event))
        async def send_mark(connection, stream_sid):
            if stream_sid:
                mark_event = {
                    "event": "mark",
                    "streamSid": stream_sid,
                    "mark": {"name": "responsePart"}
                }
                await connection.send_json(mark_event)
                mark_queue.append('responsePart')

        await asyncio.gather(receive_from_twilio(), send_to_twilio())

async def send_initial_conversation_item(openai_ws):
    """Send initial conversation item if AI talks first."""
    initial_conversation_item = {
        "type": "conversation.item.create",
        "item": {
            "type": "message",
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": "Hello there! I am your real estate AI voice assistant."
                }
            ]
        }
    }
    await openai_ws.send(json.dumps(initial_conversation_item))
    print("Sent initial conversation item")
    await openai_ws.send(json.dumps({"type": "response.create"}))
    print("Requested response creation")
    await openai_ws.send(json.dumps({"type": "response.create"}))


async def receive_conversation_item(openai_ws):
    """Receive conversation item from OpenAI."""
    try:
        async for message in openai_ws:
            response = json.loads(message)
            print("Received message from OpenAI:", response)
    except websockets.ConnectionClosed:
        print("WebSocket connection closed.")
        return None

async def initialize_session(openai_ws):
    print("initial session")
    """Control initial session with OpenAI."""
    session_update = {
        "type": "session.update",
        "session": {
            "input_audio_format": "g711_ulaw",  # Standard audio format for telephony
            "output_audio_format": "g711_ulaw",  # Standard audio format for telephony
            "voice": VOICE,
            "instructions": SYSTEM_MESSAGE,
            "modalities": ["text", "audio"],
            "temperature": 0.8,
        }
    }
    print("session_update", session_update)
    print('Sending session update:', json.dumps(session_update))
    await openai_ws.send(json.dumps(session_update))

    # Uncomment the next line to have the AI speak first
    await send_initial_conversation_item(openai_ws)


@app.post("/make-call", summary="Make an outbound call", description="Initiates a call to the specified phone number using Twilio")
async def make_call(call_request: CallRequest = Body(...)):
    """Initiate a call to a specified phone number using Twilio."""
    to_number = call_request.phone_number
    print(f"Making call to: {to_number}")

    if not to_number:
        return JSONResponse(
            status_code=400,
            content={"error": "Missing phone number"}
        )

    try:
        client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        call = client.calls.create(
            to=to_number,
            from_=TWILIO_PHONE_NUMBER,
            url=f"https://{TWILLIO_HOST}/incoming-call"
        )
        print('call',call)
        return JSONResponse(
            content={
                "success": True,
                "call_sid": call.sid,
                "status": call.status
            }
        )
    except Exception as e:
        print(f"Error making call: {str(e)}")
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)


# if __name__ == "__main__":
#     import uvicorn
#     uvicorn.run(
#         app, 
#         host="0.0.0.0", 
#         port=PORT,
#         ssl_keyfile="key.pem",
#         ssl_certfile="cert.pem"
#     )


# uvicorn main:app --host 0.0.0.0 --port 8000 --ssl-keyfile=key.pem --ssl-certfile=cert.pem  -----> run the server

# ngrok http https://localhost:8000   ------->>> run the ngrok to expose the server