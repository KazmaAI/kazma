## A photo you send is looked at, and your text goes straight into the document (2027-01-01)

**Chat** · Kazma answers from the photo in your message, and puts a text you wrote straight into the PDF or Word file.

When your message shows a picture, the model is told that the picture is in front of it: there is no file to look for and no code to run. A model that can't see pictures still gets the file.

A text from the chat goes into `generate_pdf` and `generate_docx` directly, which asks for no approval. Only a long text, over 2000 words, is written to a Markdown file first.
