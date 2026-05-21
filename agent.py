#!/usr/bin/env python
"""
agent.py
Main execution script for the local AI Restaurant Receptionist.
Sets up the Dograh Pipeline, Kokoro-82M TTS, and Ollama.
"""

import sys
import os
import argparse
from dotenv import load_dotenv
from loguru import logger
from dograh import DograhPipeline, CartesiaTTSProvider

# Load environment variables from .env file
load_dotenv()

def parse_args():
    parser = argparse.ArgumentParser(description="Dograh Local AI Restaurant Receptionist (Sarah)")
    parser.add_argument(
        "--model", 
        type=str, 
        default="llama-3.1-8b-instant", 
        help="Groq model to use (default: llama-3.1-8b-instant)"
    )
    parser.add_argument(
        "--groq-api-key", 
        type=str, 
        default=os.environ.get("GROQ_API_KEY", ""), 
        help="Groq API key (or set GROQ_API_KEY env var)"
    )
    parser.add_argument(
        "--voice", 
        type=str, 
        default="af_bella", 
        help="Kokoro voice to use (default: af_bella)"
    )
    parser.add_argument(
        "--prompt-path", 
        type=str, 
        default="prompt.txt", 
        help="Path to system prompt file"
    )
    return parser.parse_args()

def main():
    args = parse_args()
    
    # Configure logging
    logger.remove()
    logger.add(sys.stdout, format="<green>{time:HH:mm:ss}</green> | <level>{level}</level> | {message}", level="INFO")
    
    logger.info("Starting Sarah - Local AI Restaurant Receptionist...")
    
    # 1. Initialize the Dograh Pipeline
    pipeline = DograhPipeline(llm_model=args.model, groq_api_key=args.groq_api_key)
    
    # 2. Register Cartesia as the TTS provider
    tts_provider = CartesiaTTSProvider(model_id="sonic-3.5", language="hi")
    pipeline.set_tts_provider(tts_provider)
    
    # 3. Load the receptionist persona prompt
    try:
        pipeline.load_prompt(args.prompt_path)
    except FileNotFoundError:
        logger.error(f"System prompt file not found at {args.prompt_path}. Please check your files.")
        return 1
        
    # 4. Connect to Groq, initialize hardware, and start the voice loop
    try:
        pipeline.start_voice_loop()
    except Exception as e:
        logger.error(f"Failed to start receptionist voice agent: {e}")
        return 1
        
    return 0

if __name__ == "__main__":
    sys.exit(main())