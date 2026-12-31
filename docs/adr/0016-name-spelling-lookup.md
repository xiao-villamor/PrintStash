# Look up nearby spellings before access

A search for one word of five letters or more also finds titles one edit away from it. The [name lookup](../../backend/app/modules/search/lexical_query.py) used to collect every word of every passage the reader may open and then pick the near ones. At 100,000 Models that took over a second, even for a word nobody had used.

## Probe the word index

The [vocabulary lookup](../../backend/app/modules/search/vocabulary.py) starts from the typed word. An edit in the first two characters gives a whole word to look up. A later edit accepts any character, so the lookup asks the index which characters follow each beginning and jumps from one to the next. Its cost follows the length of the word and the number of different characters, not the number of words. Reading every word with the same two first letters was simpler, but took a second for 400,000 numbered file names.

PostgreSQL can sort words by language rules, where the jumps would skip accented letters. It reads its word list once and compares each word with the same patterns. That work grows with the vocabulary, but not with the passages.

## Apply access to the passages

The lookup sees words from folders the reader cannot open. Those words never leave the server. The next read returns only passages the reader may open, and its limit counts only those passages. No limit applies to the words, so hidden words cannot push out a visible one. The response never lists or suggests a word.

Response time is not constant. A word that exists only in hidden folders, or a word one edit from it, makes the server check and reject those passages. That takes longer than a word nobody has used. The full-text step already behaves this way for exact words, and the lookup adds the near ones. A signed-in reader who times many requests could learn that such a word exists somewhere, but not where, how often or in what text. Hiding this needs the same work for every search, which means reading all of the reader's passages again. We accept the difference.

The [lookup tests](../../backend/tests/integration/modules/search/test_vocabulary.py) and the [search tests](../../backend/tests/integration/modules/search/test_lexical_query.py) cover the spellings, the access rules and the amount of work.
