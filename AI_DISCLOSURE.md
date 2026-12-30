# How AI / LLMs were used in this project

1. **Code Conversion**: The original template provided Javascript files for which ChatGPT was used to convert them to Typescript files. This included adding type annotations and ensuring type safety throughout the codebase.
2. **Code Refactoring**: ChatGPT was used to refactor a single html file from the original template into multiple Svelte components. This involved breaking down the html structure into reusable components, managing state and props, and ensuring proper component & api communication.
3. **Code Cleanup** Claude was used to point out old pieces of code which could be removed from the project.
4. **Commit Messages** Claude was used to generate some of the messages that have been used for commits.
5. **Structure and Organization**: ChatGPT was asked once how to structure a svelte application with Flask backend and RASA API. The response was mostly used but we did not like how the svelte files were organized so it was not strictly followed/used.
6. **Code Generation**: We had to update the `run.sh` script and the `app.py` slightly to make it work how we wanted with Sveltekit frontend. ChatGPT was used to generate the script and explain snippets within `app.py` with function-based suggested changes. Claude was used to add a pre-commit hook and to update the README.md for the project.
7. **Searching for Solutions**: ChatGPT was used to find how we could add bun to the `devcontainer.json` file. Claude was used to help setting up the dev container for VSCode users.
8. **Training Data**: ChatGPT was used to transform information from specified sources into the .txt files under `/docs`.
9. **Flow-ending bug**: Claude was asked to write a script/function to fix the issue that we identified in the flow where the flow would basically end and not continue, keeping Milo in a state where it would often respond with "I didn't receive a proper response. Please try again."
10. **Python code**: Claude was asked to write rasa-api related code in Python (actions.py) which we stubbed (basically anything like `dispatcher` was stubbed by us and we let Claude fill it in)
11. Code Review: A Claude skill /code-review was used to help with reviewing pieces of code in a PR.
12. **Evaluation**: Claude was asked to use "DeepEval" in Python to make an automated evaluation benchmark/framework. We then filled `evaluation/specification.yaml` to match our intents and `evaluation/datasets/standard` with some samples.