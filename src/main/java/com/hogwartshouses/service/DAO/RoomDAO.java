package com.hogwartshouses.service.DAO;

import com.hogwartshouses.model.Room;

import java.util.List;

public interface RoomDAO {
 List<Room> getAllRooms();
 Room addRoom(Room room);

    Room createRoom();
}