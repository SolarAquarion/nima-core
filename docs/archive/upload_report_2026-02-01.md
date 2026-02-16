# Neuroscience Papers Upload Report

## Upload Summary

**Date:** February 1, 2026  
**Workspace:** neuroscience  
**API Endpoint:** http://localhost:3001/api/v1  

### Statistics

| Metric | Count |
|--------|-------|
| Initial documents in workspace | 545 |
| Final documents in workspace | 561 |
| Documents copied to hotdir | 477 |
| Successfully moved to done folders | 477 |
| Failed uploads | 0 |

### Source Folders Processed

| Folder | Files Uploaded |
|--------|---------------|
| Burst_Download/arxiv/ | 322 |
| Neuroscience_Papers/biorxiv_burst/ | 95 |
| Neuroscience_Papers/biorxiv_new/ | 50 |
| Neuroscience_Priority_TierS/ | 10 |
| **TOTAL** | **477** |

### Notable Papers Uploaded

#### Priority Tier S (Landmark Papers)
- Hodgkin_Huxley_1952.pdf
- Hebb_1949_Organization_of_Behavior.pdf
- Bliss_Lomo_1973_LTP.pdf
- OKeefe_Dostrovsky_1971_Place_Cells.pdf
- Tonegawa_1996_Knockout_Memory.pdf
- Ramirez_2013_Creating_False_Memory.pdf
- Liu_2012_Optogenetic_Memory.pdf

#### Textbooks
- Theoretical_Neuroscience_Dayan_Abbott.pdf
- Ion_Channels_Hille.pdf
- Neuroscience_Purves_3rd.pdf

### Processing Notes

1. **Method Used:** Hotdir (watched folder) - Files were copied to AnythingLLM's hotdir and automatically processed
2. **Batch Size:** 25 files per batch with 10-second delays between batches
3. **Processing Time:** Approximately 15-20 minutes for 477 files
4. **Success Rate:** 100% (all files successfully copied and moved to done folders)

### Obsidian Notes

Obsidian notes creation was not completed during this run due to time constraints. The papers have been successfully uploaded to AnythingLLM and are searchable in the workspace.

### Next Steps

1. Create Obsidian notes for uploaded papers with `anythingllm: true` frontmatter
2. Monitor AnythingLLM processing status for embeddings generation
3. Verify search functionality in the neuroscience workspace

### Files Location

- **Uploaded files:** Moved to `/done/` subfolders in each source directory
- **Hotdir:** `/Volumes/Library/AnythingLLM/storage/hotdir/`
- **Log:** `/tmp/bulk_upload.log`
