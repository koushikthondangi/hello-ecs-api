from fastapi import FastAPI

app = FastAPI(title="Hello ECS API", version="1.0.0")


@app.get("/")
def root():
    return {"message": "Hello from ECS Fargate!", "status": "ok"}


@app.get("/health")
def health():
    return {"status": "healthy"}
