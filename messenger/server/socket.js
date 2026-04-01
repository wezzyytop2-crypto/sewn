const { verifyToken } = require('./auth');
const { pool } = require('./db');

function setupSocket(io) {
  const onlineUsers = new Map();

  io.use((socket, next) => {
    const token = socket.handshake.auth.token;
    if (!token) return next(new Error('No token'));
    const user = verifyToken(token);
    if (!user) return next(new Error('Invalid token'));
    socket.user = user;
    next();
  });

  io.on('connection', async (socket) => {
    const userId = socket.user.id;
    onlineUsers.set(userId, socket.id);

    await pool.query('UPDATE users SET last_seen = NOW() WHERE id = $1', [userId]);

    io.emit('user_online', { user_id: userId });

    // Join all chat rooms
    const chats = await pool.query('SELECT chat_id FROM chat_members WHERE user_id = $1', [userId]);
    chats.rows.forEach(row => {
      socket.join(`chat:${row.chat_id}`);
    });

    socket.on('join_chat', (chatId) => {
      socket.join(`chat:${chatId}`);
    });

    socket.on('typing', (data) => {
      socket.to(`chat:${data.chat_id}`).emit('typing', {
        chat_id: data.chat_id,
        user_id: userId,
        username: socket.user.username
      });
    });

    socket.on('stop_typing', (data) => {
      socket.to(`chat:${data.chat_id}`).emit('stop_typing', {
        chat_id: data.chat_id,
        user_id: userId
      });
    });

    socket.on('message_read', async (data) => {
      await pool.query(
        'UPDATE messages SET is_read = true WHERE chat_id = $1 AND sender_id != $2 AND is_read = false',
        [data.chat_id, userId]
      );
      socket.to(`chat:${data.chat_id}`).emit('messages_read', {
        chat_id: data.chat_id,
        reader_id: userId
      });
    });

    socket.on('disconnect', async () => {
      onlineUsers.delete(userId);
      await pool.query('UPDATE users SET last_seen = NOW() WHERE id = $1', [userId]);
      io.emit('user_offline', { user_id: userId, last_seen: new Date() });
    });
  });

  return io;
}

module.exports = { setupSocket };
