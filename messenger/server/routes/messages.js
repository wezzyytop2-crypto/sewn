const express = require('express');
const multer = require('multer');
const path = require('path');
const { v4: uuidv4 } = require('uuid');
const { pool } = require('../db');
const { authMiddleware } = require('../auth');

const router = express.Router();
router.use(authMiddleware);

const storage = multer.diskStorage({
  destination: (req, file, cb) => {
    const type = req.params.mediaType || 'voices';
    cb(null, path.join(__dirname, '..', '..', 'uploads', type));
  },
  filename: (req, file, cb) => {
    const ext = path.extname(file.originalname) || (file.mimetype.includes('video') ? '.webm' : '.ogg');
    cb(null, `${uuidv4()}${ext}`);
  }
});

const upload = multer({ storage, limits: { fileSize: 50 * 1024 * 1024 } });

router.get('/:chatId', async (req, res) => {
  try {
    const { chatId } = req.params;
    const { before, limit = 50 } = req.query;

    const member = await pool.query(
      'SELECT 1 FROM chat_members WHERE chat_id = $1 AND user_id = $2',
      [chatId, req.user.id]
    );
    if (!member.rows.length) return res.status(403).json({ error: 'Not a member' });

    let query, params;
    if (before) {
      query = 'SELECT m.*, u.display_name as sender_display_name, u.avatar as sender_avatar FROM messages m LEFT JOIN users u ON u.id = m.sender_id WHERE m.chat_id = $1 AND m.id < $2 ORDER BY m.created_at DESC LIMIT $3';
      params = [chatId, before, limit];
    } else {
      query = 'SELECT m.*, u.display_name as sender_display_name, u.avatar as sender_avatar FROM messages m LEFT JOIN users u ON u.id = m.sender_id WHERE m.chat_id = $1 ORDER BY m.created_at DESC LIMIT $2';
      params = [chatId, limit];
    }

    const result = await pool.query(query, params);

    await pool.query(
      'UPDATE messages SET is_read = true WHERE chat_id = $1 AND sender_id != $2 AND is_read = false',
      [chatId, req.user.id]
    );

    res.json({ messages: result.rows.reverse() });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/send', async (req, res) => {
  try {
    const { chat_id, content, type = 'text', reply_to } = req.body;

    const member = await pool.query(
      'SELECT 1 FROM chat_members WHERE chat_id = $1 AND user_id = $2',
      [chat_id, req.user.id]
    );
    if (!member.rows.length) return res.status(403).json({ error: 'Not a member' });

    const user = await pool.query('SELECT display_name FROM users WHERE id = $1', [req.user.id]);

    const result = await pool.query(
      'INSERT INTO messages (chat_id, sender_id, sender_name, type, content, reply_to) VALUES ($1, $2, $3, $4, $5, $6) RETURNING *',
      [chat_id, req.user.id, user.rows[0].display_name, type, content, reply_to || null]
    );

    const message = result.rows[0];
    message.sender_display_name = user.rows[0].display_name;

    req.app.get('io')?.to(`chat:${chat_id}`).emit('new_message', message);

    res.json({ message });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/upload/:mediaType', upload.single('media'), async (req, res) => {
  try {
    const { chat_id, duration } = req.body;
    const mediaType = req.params.mediaType;

    if (!req.file) return res.status(400).json({ error: 'No file' });

    const member = await pool.query(
      'SELECT 1 FROM chat_members WHERE chat_id = $1 AND user_id = $2',
      [chat_id, req.user.id]
    );
    if (!member.rows.length) return res.status(403).json({ error: 'Not a member' });

    const user = await pool.query('SELECT display_name FROM users WHERE id = $1', [req.user.id]);
    const mediaUrl = `/uploads/${mediaType}/${req.file.filename}`;
    const msgType = mediaType === 'videos' ? 'video_circle' : 'voice';

    const result = await pool.query(
      'INSERT INTO messages (chat_id, sender_id, sender_name, type, media_url, media_duration) VALUES ($1, $2, $3, $4, $5, $6) RETURNING *',
      [chat_id, req.user.id, user.rows[0].display_name, msgType, mediaUrl, parseFloat(duration) || 0]
    );

    const message = result.rows[0];
    message.sender_display_name = user.rows[0].display_name;

    req.app.get('io')?.to(`chat:${chat_id}`).emit('new_message', message);

    res.json({ message });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

module.exports = router;
