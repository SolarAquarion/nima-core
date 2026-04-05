#!/usr/bin/env python3
"""NER backfill with LLM extraction using MiniMax-M2.7."""
import sqlite3, time, json, sys, os, re
sys.path.insert(0, '/Users/lilu/.openclaw/workspace/nima-core')
from nima_core.config import _load_nima_dotenv
_load_nima_dotenv()
from nima_core.llm_client import llm_complete

DB = os.path.expanduser('~/.nima/memory/nima.db')

def upsert_entity(db, name, etype, method):
    """Get or create entity with correct schema."""
    name_lower = name.lower().strip()
    etype_upper = etype.upper().strip()
    row = db.execute('SELECT id FROM entities WHERE name = ? COLLATE NOCASE AND type = ?', 
                     (name_lower, etype_upper)).fetchone()
    if row:
        db.execute('UPDATE entities SET mention_count = mention_count + 1 WHERE id = ?', (row[0],))
        return row[0]
    
    now_ms = int(time.time() * 1000)
    now_iso = time.strftime('%Y-%m-%dT%H:%M:%S')
    cur = db.execute('''
        INSERT INTO entities 
        (name, type, mention_count, first_seen, last_seen, extraction_method, 
         created_at, updated_at, occurrence_count, total_occurrences,
         properties_json, attributes_json, attributes, workspace_path, contextual_context, confidence)
        VALUES (?, ?, 1, ?, ?, ?, ?, ?, 1, '1', '{}', '', '', '', '', 0.7)
    ''', (name_lower, etype_upper, now_ms, now_iso, method, now_iso, now_iso))
    return cur.lastrowid

def main():
    db = sqlite3.connect(DB)
    db.execute('PRAGMA journal_mode=WAL')
    
    # Stable worklist
    missing = db.execute('''
        SELECT id, text FROM memory_nodes 
        WHERE id NOT IN (SELECT DISTINCT memory_id FROM memory_entities)
        AND text IS NOT NULL AND length(text) > 10
        ORDER BY id ASC
    ''').fetchall()
    
    total = len(missing)
    print(f'Total missing NER: {total}')
    if total == 0:
        print('Nothing to do!')
        db.close()
        return
    
    start = time.time()
    link_count = 0
    llm_calls = 0
    llm_success = 0
    now_ms = int(time.time() * 1000)
    
    for idx, (mid, text) in enumerate(missing):
        text_str = str(text or '')[:2000]
        if len(text_str.strip()) < 15:
            continue
        
        entities_list = []
        
        # Pattern extraction
        for e in set(re.findall(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', text_str)):
            entities_list.append((e, 'EMAIL', 'pattern'))
        for u in set(re.findall(r'https?://[^\s<>"\']+', text_str)):
            entities_list.append((u, 'URL', 'pattern'))
        for d in set(re.findall(r'\b\d{4}-\d{2}-\d{2}\b', text_str)):
            entities_list.append((d, 'DATE', 'pattern'))
        for ip in set(re.findall(r'\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b', text_str)):
            parts = ip.split('.')
            if all(0 <= int(p) <= 255 for p in parts if p.isdigit()):
                entities_list.append((ip, 'IP_ADDRESS', 'pattern'))
        
        # Proper nouns (heuristic: capitalized words, skip sentence starters)
        sentences = re.split(r'[.!?\n]', text_str)
        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            words = sent.split()
            for i, w in enumerate(words):
                clean = re.sub(r'[^a-zA-Z]', '', w)
                if len(clean) >= 3 and clean[0].isupper() and clean[1:].islower():
                    # Skip if first word + too generic
                    skip = {'The', 'This', 'That', 'These', 'There', 'Their', 'They', 'What', 'When', 'Where', 
                            'How', 'Why', 'Which', 'Some', 'Just', 'Not', 'And', 'For', 'But', 'You', 'Your',
                            'I', 'It', 'Is', 'In', 'On', 'At', 'To', 'Of', 'Or', 'As', 'So', 'Do', 'Did',
                            'A', 'An', 'All', 'Any', 'Are', 'Was', 'Were', 'Be', 'Been', 'Being', 'Can', 'Will',
                            'We', 'Our', 'My', 'Me', 'He', 'She', 'His', 'Her', 'Him', 'No', 'Yes', 'Also',
                            'After', 'Before', 'Between', 'Under', 'Over', 'Through', 'With', 'Without', 'About',
                            'Then', 'Once', 'Even', 'Only', 'More', 'Most', 'Much', 'Very', 'Now', 'Here'}
                    if clean not in skip and (clean, 'PERSON') not in entities_list:
                        entities_list.append((clean, 'PERSON', 'pattern'))
        
        # LLM every 3rd one for richer extraction
        if idx % 3 == 0:
            try:
                result = llm_complete(
                    f'Extract named entities as JSON only: {{"entities": [{{"name": "X", "type": "CONCEPT"}}]}}\n\n{text_str[:1200]}',
                    max_tokens=300, timeout=20,
                    system='Extract people, orgs, tools, concepts, events, products, places. Types: PERSON, ORGANIZATION, TOOL, CONCEPT, EVENT, PRODUCT, LOCATION, DATE, PROJECT. Return ONLY JSON.'
                )
                llm_calls += 1
                if result:
                    try:
                        jm = re.search(r'\{.*\}', result, re.DOTALL)
                        if jm:
                            parsed = json.loads(jm.group())
                            for ent in parsed.get('entities', []):
                                n = str(ent.get('name', '')).strip()
                                t = str(ent.get('type', 'CONCEPT')).strip()
                                if n and len(n) > 1 and n.lower() not in {'the', 'and', 'for'}:
                                    entities_list.append((n, t, 'llm'))
                                    llm_success += 1
                    except:
                        pass
            except:
                pass
        
        # Deduplicate and store
        seen = set()
        for name, etype, method in entities_list:
            key = (name.lower(), etype.upper())
            if key in seen:
                continue
            seen.add(key)
            
            eid = upsert_entity(db, name, etype, method)
            db.execute('INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role, enriched_at) VALUES (?, ?, ?, ?)',
                      (mid, eid, etype.lower(), now_ms))
            link_count += 1
        
        if idx % 200 == 0 and idx > 0:
            db.commit()
            elapsed = time.time() - start
            rate = idx / elapsed
            print(f'  {idx}/{total} ({idx/total*100:.1f}%) - {link_count} links - LLM: {llm_success}/{llm_calls} - ETA: {(total-idx)/rate:.0f}s')
        
        time.sleep(0.25)  # ~4 req/s

    db.commit()
    final = db.execute('SELECT COUNT(DISTINCT memory_id) FROM memory_entities').fetchone()[0]
    ecount = db.execute('SELECT COUNT(*) FROM entities').fetchone()[0]
    elapsed = time.time() - start
    print(f'\n✅ Done in {elapsed:.0f}s')
    print(f'  Memories with entities: {final}')
    print(f'  Total entities: {ecount}')
    print(f'  Links created: {link_count}')
    print(f'  LLM: {llm_success}/{llm_calls} succeeded')
    db.close()

if __name__ == '__main__':
    main()
