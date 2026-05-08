import fitz  # PyMuPDF
import os
import glob

PDF_DIR = "pdfs"
CORPUS_DIR = "corpus"

def convert_pdfs():
    if not os.path.exists(PDF_DIR):
        print(f"Directory '{PDF_DIR}' not found.")
        return

    if not os.path.exists(CORPUS_DIR):
        os.makedirs(CORPUS_DIR)

    pdf_files = glob.glob(os.path.join(PDF_DIR, "*.pdf"))
    
    if not pdf_files:
        print(f"No PDF files found in '{PDF_DIR}'.")
        return

    print(f"Found {len(pdf_files)} PDF files. Starting extraction...")

    for pdf_path in pdf_files:
        filename = os.path.basename(pdf_path)
        txt_filename = os.path.splitext(filename)[0] + ".txt"
        txt_path = os.path.join(CORPUS_DIR, txt_filename)

        print(f"Extracting: {filename} -> {txt_filename}")
        
        try:
            doc = fitz.open(pdf_path)
            full_text = []
            
            for page_num in range(len(doc)):
                page = doc.load_page(page_num)
                full_text.append(page.get_text())
            
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write("\n".join(full_text))
                
            doc.close()
        except Exception as e:
            print(f"Error processing {filename}: {e}")

    print("Extraction complete. Text files are now in the 'corpus/' folder.")

if __name__ == "__main__":
    convert_pdfs()
