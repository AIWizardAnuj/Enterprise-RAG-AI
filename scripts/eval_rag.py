import ast
import sys
from pathlib import Path

import pandas as pd
from datasets import Dataset
from dotenv import load_dotenv
from langchain_aws import BedrockEmbeddings
from langchain_groq import ChatGroq
from ragas import evaluate
from ragas.metrics import answer_relevancy, context_recall, faithfulness
from ragas.run_config import RunConfig

# Ensure project root is on sys.path and load local .env
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv()

from app.config import settings

# 1. Load your already-generated answers & contexts from eval_results.csv
df = pd.read_csv("eval_results.csv")

col_map = {
    "user_input": "question",
    "response": "answer",
    "retrieved_contexts": "contexts",
    "reference": "ground_truth",
}
df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})

df["contexts"] = df["contexts"].apply(
    lambda x: ast.literal_eval(x) if isinstance(x, str) else x
)

# Use .head(3) for a quick smoke test, or remove it to score all 20
dataset = Dataset.from_pandas(df[["question", "answer", "contexts", "ground_truth"]])

# 2. Use Groq (openai/gpt-oss-120b) as the Ragas judge LLM
judge_llm = ChatGroq(
    model="openai/gpt-oss-120b",
    temperature=0,
    max_tokens=8192,
    reasoning_format="hidden",
    reasoning_effort="low",  # massive speedup for structured Ragas JSON
    timeout=120,
    max_retries=5,
)
judge_embeddings = BedrockEmbeddings(
    model_id="amazon.titan-embed-text-v2:0",
    region_name=settings().aws_region,
)

# 3. Run evaluation
answer_relevancy.strictness = 1
run_config = RunConfig(max_workers=4, timeout=180, max_retries=5, max_wait=60)

scores = evaluate(
    dataset=dataset,
    metrics=[context_recall, faithfulness, answer_relevancy],
    llm=judge_llm,
    embeddings=judge_embeddings,
    run_config=run_config,
)

print("\n=== RAGAS EVALUATION RESULTS ===")
print(scores)
scores.to_pandas().to_csv("eval_results_scored.csv", index=False)