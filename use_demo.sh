
# 步骤 1: 导出
python main.py --book_name test_books/xxx.epub --export_json_dir output/xxx_json

# 步骤 2: 翻译（启用上下文）
python main.py --book_name test_books/xxx.epub --translate_json_dir output/xxx_json  --use_context --context_paragraph_limit 3

# 步骤 3: 重建
python main.py --book_name test_books/xxx.epub --rebuild_from_json_dir output/xxx_json

