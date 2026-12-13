# CampusBuddy AI – Project Report

## Introduction
CampusBuddy AI is a student-focused conversational assistant for academic learning, programming, exam preparation, assignments, projects and career guidance.

## Objectives
- Explain academic concepts clearly.
- Support C, Java and Python programming.
- Assist with exam preparation and study planning.
- Provide assignment, project and career guidance.

## Technologies
Python, Streamlit, Google Gemini API and GitHub.

## Workflow
A student submits a question; the Streamlit app sends the conversation and assistant instructions to the Google Gemini API; the response is displayed in the chat interface.

## Security
The API key is read from Streamlit Secrets or an environment variable. It must never be committed to source control.

## Limitations
The application requires internet access, a valid API key and available API quota. It does not automatically know private college information.

## Conclusion
CampusBuddy AI demonstrates an AI-powered web assistant that supports common student learning and preparation needs.
