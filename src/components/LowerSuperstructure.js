import React from 'react';
import { Box, Paper } from '@mui/material';
import Chart from './Chart';

const LowerSuperstructure = () => (
  <Box sx={{ p: 0, pt: 0, width: '100%', maxWidth: 'none', mx: 0, minWidth: 0, bgcolor: 'white' }}>
    <Paper elevation={2} sx={{ p: 1.5, minWidth: 0, width: '100%', height: 'calc(100vh - 235px)', overflow: 'auto' }}>
      <Chart compact pier={6} />
    </Paper>
  </Box>
);

export default LowerSuperstructure;
