import React, { useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, CircularProgress, Paper, TextField, Typography } from '@mui/material';
import axios from 'axios';

const MAX_QUESTION = 500;
const EXAMPLES = [
  'Was B27 Strain(8) flagged in January 2016?',
  'What construction was under way in June 2016?',
  'How risky was B27 Strain(1) in May 2016?',
  'How does the thesis set the anomaly threshold?',
];

const Bridgebot = () => {
  const [messages, setMessages] = useState([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' });
  }, [messages, busy, error]);

  const ask = async (raw) => {
    const text = raw.trim();
    if (!text || busy) return;
    const history = messages.slice(-4).map(({ role, content }) => ({ role, content }));
    setMessages((current) => [...current, { role: 'user', content: text }]);
    setQuestion('');
    setError(null);
    setBusy(true);
    try {
      const { data } = await axios.post('/api/chatbot/ask', { question: text, history });
      setMessages((current) => [...current, { role: 'assistant', content: data.answer, sources: data.sources || [] }]);
    } catch (err) {
      // Put the question back so it can be sent again.
      setMessages((current) => current.slice(0, -1));
      setQuestion(text);
      setError(err.response?.data?.error || 'Bridgebot is offline right now.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Box sx={{ height: '100vh', pt: '76px', pb: 2, px: 2, display: 'flex', flexDirection: 'column', maxWidth: 860, mx: 'auto' }}>
      <Typography variant="h5" component="h1">Bridgebot</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Ask about the bridge-monitoring thesis, saved sensor readings, flagged anomalies and the construction log.
      </Typography>

      <Box role="log" aria-live="polite" sx={{ flex: 1, overflowY: 'auto', minHeight: 0, pr: 1 }}>
        {messages.length === 0 && !busy && (
          <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 1 }}>
            {EXAMPLES.map((example) => (
              <Button key={example} variant="outlined" size="small" onClick={() => ask(example)} sx={{ textTransform: 'none', textAlign: 'left' }}>
                {example}
              </Button>
            ))}
          </Box>
        )}
        {messages.map((message, index) => (
          <Box key={index} sx={{ display: 'flex', justifyContent: message.role === 'user' ? 'flex-end' : 'flex-start', mb: 1.5 }}>
            <Paper
              variant="outlined"
              sx={{
                p: 1.5,
                maxWidth: '85%',
                overflowWrap: 'anywhere',
                ...(message.role === 'user' && { bgcolor: '#353849', color: 'white' }),
              }}
            >
              <Typography sx={{ whiteSpace: 'pre-wrap' }}>{message.content}</Typography>
              {message.sources?.length > 0 && (
                <Box component="details" sx={{ mt: 1, fontSize: '0.85rem', color: 'text.secondary' }}>
                  <summary style={{ cursor: 'pointer' }}>Thesis sections searched</summary>
                  <Box component="ul" sx={{ pl: 2.5, mt: 0.5 }}>
                    {message.sources.map((source) => <li key={source}>{source}</li>)}
                  </Box>
                </Box>
              )}
            </Paper>
          </Box>
        ))}
        {busy && (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, color: 'text.secondary' }}>
            <CircularProgress size={18} />
            <Typography variant="body2">Looking that up…</Typography>
          </Box>
        )}
        <div ref={endRef} />
      </Box>

      {error && <Alert severity="error" sx={{ mt: 1 }}>{error}</Alert>}
      <Box
        component="form"
        onSubmit={(event) => { event.preventDefault(); ask(question); }}
        sx={{ display: 'flex', gap: 1, mt: 2 }}
      >
        <TextField
          fullWidth
          size="small"
          label="Your question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          inputProps={{ maxLength: MAX_QUESTION }}
        />
        <Button type="submit" variant="contained" disabled={busy || !question.trim()}>Ask</Button>
      </Box>
      <Typography variant="caption" color="text.secondary" sx={{ mt: 1 }}>
        Sensor facts come from saved results, not live data. Thesis explanations are written by an AI model and can be wrong.
      </Typography>
    </Box>
  );
};

export default Bridgebot;
