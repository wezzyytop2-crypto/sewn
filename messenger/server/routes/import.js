const express = require('express');
const multer = require('multer');
const path = require('path');
const fs = require('fs');
const { v4: uuidv4 } = require('uuid');
const { pool } = require('../db');
const { authMiddleware } = require('../auth');

const router = express.Router();
router.use(authMiddleware);

const importStorage = multer.diskStorage({
  destination: (req, file, cb) => {
    const dir = path.join(__dirname, '..', '..', 'uploads', 'imports');
    cb(null, dir);
  },
  filename: (req, file, cb) => {
    cb(null, `${uuidv4()}_${file.originalname}`);
  }
});

const uploadImport = multer({ storage: importStorage, limits: { fileSize: 200 * 1024 * 1024 } });

router.post('/telegram', uploadImport.fields([
  { name: 'json_file', maxCount: 1 },
  { name: 'media_files', maxCount: 500 }
]), async (req, res) => {
  const client = await pool.connect();
  try {
    const jsonFile = req.files['json_file']?.[0];
    if (!jsonFile) return res.status(400).json({ error: 'No JSON file' });

    const rawData = fs.readFileSync(jsonFile.path, 'utf8');
    const data = JSON.parse(rawData);

    const mediaFiles = req.files['media_files'] || [];
    const mediaMap = {};
    mediaFiles.forEach(f => {
      mediaMap[f.originalname] = f.filename;
    });

    await client.query('BEGIN');

    const chatName = data.name || 'Imported Chat';
    const targetUserId = req.body.target_user_id;
    let chatId;

    if (targetUserId) {
      // Create a real private chat with imported history
      const existing = await client.query(
        `SELECT c.id FROM chats c
         JOIN chat_members cm1 ON cm1.chat_id = c.id AND cm1.user_id = $1
         JOIN chat_members cm2 ON cm2.chat_id = c.id AND cm2.user_id = $2
         WHERE c.type = 'private'`,
        [req.user.id, targetUserId]
      );

      if (existing.rows.length) {
        chatId = existing.rows[0].id;
      } else {
        const chatResult = await client.query(
          'INSERT INTO chats (type, name) VALUES ($1, $2) RETURNING id',
          ['private', chatName]
        );
        chatId = chatResult.rows[0].id;
        await client.query('INSERT INTO chat_members (chat_id, user_id) VALUES ($1, $2)', [chatId, req.user.id]);
        await client.query('INSERT INTO chat_members (chat_id, user_id) VALUES ($1, $2)', [chatId, targetUserId]);
      }
    } else {
      // Legacy: import-only chat
      const chatResult = await client.query(
        'INSERT INTO chats (type, name) VALUES ($1, $2) RETURNING id',
        ['imported', chatName]
      );
      chatId = chatResult.rows[0].id;
      await client.query('INSERT INTO chat_members (chat_id, user_id) VALUES ($1, $2)', [chatId, req.user.id]);
    }

    await client.query(
      'INSERT INTO imported_chats (user_id, chat_id, source, original_name) VALUES ($1, $2, $3, $4)',
      [req.user.id, chatId, 'telegram', chatName]
    );

    const messages = data.messages || [];
    let imported = 0;

    for (const msg of messages) {
      if (msg.type !== 'message') continue;

      const senderName = msg.from || msg.actor || 'Unknown';
      let msgType = 'text';
      let content = '';
      let mediaUrl = null;
      let duration = null;

      if (typeof msg.text === 'string') {
        content = msg.text;
      } else if (Array.isArray(msg.text)) {
        content = msg.text.map(part => {
          if (typeof part === 'string') return part;
          if (part.type === 'link' || part.type === 'text_link') return part.text;
          if (part.type === 'bold') return part.text;
          if (part.type === 'italic') return part.text;
          if (part.type === 'code') return part.text;
          return part.text || '';
        }).join('');
      }

      if (msg.media_type === 'voice_message') {
        msgType = 'voice';
        duration = msg.duration_seconds || 0;
        if (msg.file) {
          const basename = path.basename(msg.file);
          if (mediaMap[basename]) {
            const destDir = path.join(__dirname, '..', '..', 'uploads', 'voices');
            const dest = path.join(destDir, mediaMap[basename]);
            const src = path.join(__dirname, '..', '..', 'uploads', 'imports', mediaMap[basename]);
            if (fs.existsSync(src)) {
              fs.copyFileSync(src, dest);
              mediaUrl = `/uploads/voices/${mediaMap[basename]}`;
            }
          }
        }
      } else if (msg.media_type === 'video_message') {
        msgType = 'video_circle';
        duration = msg.duration_seconds || 0;
        if (msg.file) {
          const basename = path.basename(msg.file);
          if (mediaMap[basename]) {
            const destDir = path.join(__dirname, '..', '..', 'uploads', 'videos');
            const dest = path.join(destDir, mediaMap[basename]);
            const src = path.join(__dirname, '..', '..', 'uploads', 'imports', mediaMap[basename]);
            if (fs.existsSync(src)) {
              fs.copyFileSync(src, dest);
              mediaUrl = `/uploads/videos/${mediaMap[basename]}`;
            }
          }
        }
      } else if (msg.photo || msg.media_type === 'sticker') {
        msgType = 'text';
        if (msg.photo) content = content || '[Photo]';
        if (msg.media_type === 'sticker') content = content || msg.sticker_emoji || '[Sticker]';
      }

      if (!content && !mediaUrl) continue;

      const createdAt = msg.date ? new Date(msg.date) : new Date();

      await client.query(
        'INSERT INTO messages (chat_id, sender_id, sender_name, type, content, media_url, media_duration, created_at, forwarded_from) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)',
        [chatId, req.user.id, senderName, msgType, content || null, mediaUrl, duration, createdAt, msg.forwarded_from || null]
      );
      imported++;
    }

    await client.query('COMMIT');

    fs.unlinkSync(jsonFile.path);

    res.json({ chat_id: chatId, imported_count: imported, chat_name: chatName });
  } catch (err) {
    await client.query('ROLLBACK');
    console.error('Import error:', err);
    res.status(500).json({ error: 'Import failed: ' + err.message });
  } finally {
    client.release();
  }
});

module.exports = router;
